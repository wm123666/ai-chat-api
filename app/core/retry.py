from openai import APIConnectionError, APITimeoutError, RateLimitError


def is_retryable(exc: Exception) -> bool:
    """判断异常是否属于可重试的网络/限流类错误。"""
    return isinstance(exc, (APIConnectionError, APITimeoutError, RateLimitError, TimeoutError, ConnectionError))