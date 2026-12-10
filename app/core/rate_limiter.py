"""单模型限流：TPM（每分钟 Token）+ TPS（每秒请求）+ 并发数组合控制。

## 策略来源
限流配额存放在 `ModelSetting.extra_params`（JSON）里，例如：
    {"tpm": 200000, "tps": 10, "max_concurrency": 5}

三个维度相互独立、可任意省略，省略即该维度不限制：
- `max_concurrency`：同时在途的请求数上限；
- `tps`：1 秒滑动窗口内允许发起的请求数；
- `tpm`：60 秒滑动窗口内允许消耗的 Token 总数。

## 与主备切换的配合
本模块只回答"现在能不能发给这个模型"，不做排队等待。
`OpenAICompatibleProvider` 拿到 False 后会跳过当前模型、改用候选链上的下一个模型；
全部候选都被限流时才由 Provider 返回 429 RATE_LIMITED。
这样限流与故障重试共用同一条 fallback 路径，避免请求把网关连接池堵死。

## 口径说明
TPM 统计的是"已完成调用"的实际 Token 用量（见 `release`），
请求准入时无法预知本次会消耗多少 Token，因此单次请求可能小幅越界。
这是刻意取舍：换取零分词开销，同时保证长期速率贴合配额。

## 部署边界
窗口计数器保存在进程内存，多 worker 部署时每个进程各自计数、互不可见。
需要全局精确限流时，应把 `_request_times` / `_token_events` 迁移到 Redis（如 ZSET 滑动窗口）。
"""

import time
from collections import deque

from ..orm.schemas import ModelSetting

# TPM 窗口长度：与"每分钟 Token"的定义保持一致
_TOKEN_WINDOW_SECONDS = 60.0
# TPS 窗口长度：精确的 1 秒滑动窗口
_REQUEST_WINDOW_SECONDS = 1.0


def _positive_int(value: object) -> int | None:
    """把配置值转成正整数；非法值或非正数按"未配置"处理（返回 None）。

    配置来自 JSON，可能出现字符串（"100"）、浮点（100.0）或脏值（"abc"），
    这里统一尝试转 int，转换失败则视为不限制，避免错误配置把整条链路限死。
    """
    if value is None:
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


class RateLimitPolicy:
    """单个模型的三维度限流策略，属性为 None 表示该维度不限制。"""

    def __init__(
        self,
        tpm: int | None = None,
        tps: int | None = None,
        max_concurrency: int | None = None,
    ):
        self.tpm = tpm
        self.tps = tps
        self.max_concurrency = max_concurrency

    @classmethod
    def from_extra_params(cls, extra_params: dict | None) -> "RateLimitPolicy":
        """从 `ModelSetting.extra_params` 解析策略，缺失或非法字段按不限制处理。"""
        data = extra_params or {}
        return cls(
            tpm=_positive_int(data.get("tpm")),
            tps=_positive_int(data.get("tps")),
            max_concurrency=_positive_int(data.get("max_concurrency")),
        )

    def __eq__(self, other: object) -> bool:
        # 仅用于 get_limiter 判断配置是否变化，从而决定要不要重建限流器
        if not isinstance(other, RateLimitPolicy):
            return NotImplemented
        return (self.tpm, self.tps, self.max_concurrency) == (
            other.tpm,
            other.tps,
            other.max_concurrency,
        )

    def __repr__(self) -> str:
        # 便于在 model_rate_limited 告警日志里直接看到当前生效的配额
        return (
            f"RateLimitPolicy(tpm={self.tpm}, tps={self.tps}, "
            f"max_concurrency={self.max_concurrency})"
        )


class ModelRateLimiter:
    """单模型限流器，非阻塞获取：拿不到配额时由调用方切换备用模型。

    内部维护三个状态：
    - `_inflight`：当前在途请求数，对应 max_concurrency；
    - `_request_times`：最近 1 秒内每次准入的时间戳，对应 tps；
    - `_token_events`：最近 60 秒内每次调用结束登记的 (时间, Token 数)，对应 tpm。

    `_tokens_in_window` 是 `_token_events` 中 Token 的累计和。
    单独维护这个值，是为了让每次准入判断都是 O(1)，
    而不是每次遍历整个 deque 求和（高 QPS 下差异明显）。

    线程模型：所有方法都是同步且无 await 的纯内存操作，
    在单个事件循环线程内天然串行，因此不需要加锁。
    """

    def __init__(self, policy: RateLimitPolicy):
        self.policy = policy
        self._request_times: deque[float] = deque()
        self._token_events: deque[tuple[float, int]] = deque()
        self._tokens_in_window = 0
        self._inflight = 0

    def _prune(self, now: float) -> None:
        """清理已滑出窗口的记录，保证两个 deque 只保留窗口内的数据。"""
        # 1 秒窗口外的请求不再计入 TPS
        while self._request_times and now - self._request_times[0] >= _REQUEST_WINDOW_SECONDS:
            self._request_times.popleft()
        # 60 秒窗口外的 Token 事件不再计入 TPM，同时从累计和中扣除
        while self._token_events and now - self._token_events[0][0] >= _TOKEN_WINDOW_SECONDS:
            _, tokens = self._token_events.popleft()
            self._tokens_in_window -= tokens

    def try_acquire(self, now: float | None = None) -> bool:
        """尝试占用一个请求名额：依次校验并发数、TPS、TPM，全部通过才计数。

        返回 False 表示当前模型已触顶，调用方应切换备用模型而不是重试本模型。
        校验顺序按"判断成本 + 触顶概率"排列：并发数是纯整数比较，最便宜；
        TPS 只需看 deque 长度；TPM 涉及窗口累计，放最后。
        """
        current = time.monotonic() if now is None else now
        self._prune(current)
        policy = self.policy
        if policy.max_concurrency is not None and self._inflight >= policy.max_concurrency:
            return False
        if policy.tps is not None and len(self._request_times) >= policy.tps:
            return False
        if policy.tpm is not None and self._tokens_in_window >= policy.tpm:
            return False
        # 三个维度都通过后才真正占用名额，避免校验失败时留下脏计数
        self._inflight += 1
        self._request_times.append(current)
        return True

    def release(self, tokens: int = 0, now: float | None = None) -> None:
        """释放并发名额，并登记本次实际消耗的 Token（用于 TPM 窗口）。

        - 成功、失败、流式中途断开都必须调用，否则并发名额会被永久占用；
        - `tokens` 为本次调用的实际用量（输入 + 输出），0 表示不登记（如失败调用）；
        - 登记时间取"调用结束时刻"，因此 TPM 约束的是已完成消耗的速率；
        - `now` 仅用于测试注入，生产调用保持默认的 `time.monotonic()`。
        """
        self._inflight = max(0, self._inflight - 1)
        if tokens > 0:
            current = time.monotonic() if now is None else now
            self._token_events.append((current, tokens))
            self._tokens_in_window += tokens


# 进程内单例注册表：key 为 ModelSetting.id，容量等于模型配置数量，不会无限增长
_LIMITERS: dict[str, ModelRateLimiter] = {}


def get_limiter(model_setting: ModelSetting) -> ModelRateLimiter:
    """按模型 id 取限流器；extra_params 变更时重建，保证配置热更新生效。

    重建意味着窗口计数清零——这是可接受的：配额调整本身就意味着统计口径变化。
    同一模型连续调用会复用同一个实例，从而共享并发与速率窗口。
    """
    policy = RateLimitPolicy.from_extra_params(model_setting.extra_params)
    limiter = _LIMITERS.get(model_setting.id)
    if limiter is None or limiter.policy != policy:
        limiter = ModelRateLimiter(policy)
        _LIMITERS[model_setting.id] = limiter
    return limiter
