import asyncio

from openai import APIConnectionError, APITimeoutError, RateLimitError


# 单个模型内部的最大尝试次数（不含切换备用模型）
MAX_ATTEMPTS_PER_MODEL = 3
# 指数退避基数：第 1 次失败等 0.5s，第 2 次等 1s，第 3 次等 2s
BACKOFF_BASE_SECONDS = 0.5


def is_retryable(exc: Exception) -> bool:
    """判断异常是否属于可重试的网络/限流类错误。"""
    return isinstance(exc, (APIConnectionError, APITimeoutError, RateLimitError, TimeoutError, ConnectionError))


def backoff_seconds(attempt: int) -> float:
    """返回第 `attempt` 次失败后的等待秒数（attempt 从 1 开始）。"""
    return BACKOFF_BASE_SECONDS * (2 ** max(0, attempt - 1))


async def sleep_backoff(attempt: int) -> None:
    """按指数退避等待，供异步调用链在重试前使用。"""
    await asyncio.sleep(backoff_seconds(attempt))
