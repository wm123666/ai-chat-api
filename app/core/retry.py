import asyncio

from openai import APIConnectionError, APITimeoutError, RateLimitError

from .errors import GatewayError


# 单个模型内部的最大尝试次数（不含切换备用模型）
MAX_ATTEMPTS_PER_MODEL = 3
# 指数退避基数：第 1 次失败等 0.5s，第 2 次等 1s，第 3 次等 2s
BACKOFF_BASE_SECONDS = 0.5
# 除 5xx 外，这些 HTTP 状态码同样代表可以重试的临时故障
RETRYABLE_STATUS_CODES = {408, 409, 425, 429}
# 上游判定「请求本身有问题」的 4xx：问题在调用方输入侧，可自行修正后重试，
# 因此保留原始状态码而不是一律折叠成 502；401/403 属于网关密钥配置问题，
# 429 已单独归入限流，均不在此列。
CALLER_FIXABLE_STATUS_CODES = {400, 413, 415, 422}


def is_retryable(exc: Exception) -> bool:
    """判断异常是否属于可重试的网络、限流或上游临时故障。"""
    if isinstance(
        exc,
        (APIConnectionError, APITimeoutError, RateLimitError, TimeoutError, ConnectionError),
    ):
        return True
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and (status >= 500 or status in RETRYABLE_STATUS_CODES):
        return True
    return False


def backoff_seconds(attempt: int) -> float:
    """返回第 `attempt` 次失败后的等待秒数（attempt 从 1 开始）。"""
    return BACKOFF_BASE_SECONDS * (2 ** max(0, attempt - 1))


async def sleep_backoff(attempt: int) -> None:
    """按指数退避等待，供异步调用链在重试前使用。"""
    await asyncio.sleep(backoff_seconds(attempt))


def error_code_for(exc: Exception) -> str:
    """把异常归类成稳定的审计错误码，避免直接暴露 SDK 类名。"""
    if isinstance(exc, GatewayError):
        return exc.code
    if isinstance(exc, (APITimeoutError, TimeoutError)):
        return "UPSTREAM_TIMEOUT"
    if isinstance(exc, APIConnectionError):
        return "UPSTREAM_UNREACHABLE"
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        if status in (401, 403):
            return "AUTH_FAILED"
        if status == 429:
            return "RATE_LIMITED"
        if status == 408:
            return "UPSTREAM_TIMEOUT"
        if status >= 500:
            return "UPSTREAM_5XX"
        return "UPSTREAM_HTTP_ERROR"
    return exc.__class__.__name__


def to_gateway_error(exc: Exception) -> GatewayError | None:
    """把已识别的上游异常转换成对调用方友好的 GatewayError。

    未识别的异常返回 None，由调用方原样抛出，避免掩盖程序自身的问题。
    """
    if isinstance(exc, GatewayError):
        return exc
    if isinstance(exc, (APITimeoutError, TimeoutError)):
        return GatewayError("UPSTREAM_TIMEOUT", "上游模型调用超时", 504)
    if isinstance(exc, APIConnectionError):
        return GatewayError("UPSTREAM_UNREACHABLE", "无法连接上游模型服务", 502)
    status = getattr(exc, "status_code", None)
    if isinstance(status, int):
        if status in (401, 403):
            return GatewayError("AUTH_FAILED", "上游模型认证失败，请检查 API Key", 502)
        if status == 429:
            return GatewayError("RATE_LIMITED", "上游模型限流，请稍后重试", 429)
        if status == 408:
            return GatewayError("UPSTREAM_TIMEOUT", "上游模型调用超时", 504)
        if status >= 500:
            return GatewayError("UPSTREAM_5XX", "上游模型服务异常", 502)
        if status in CALLER_FIXABLE_STATUS_CODES:
            # 请求侧错误（参数非法、请求体过大等）：保留上游状态码，调用方可直接修正
            return GatewayError(
                "UPSTREAM_HTTP_ERROR",
                f"上游模型拒绝了本次请求（HTTP {status}），请检查请求参数",
                status,
            )
        return GatewayError("UPSTREAM_HTTP_ERROR", f"上游模型返回 HTTP {status}", 502)
    return None
