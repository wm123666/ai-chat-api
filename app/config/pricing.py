"""模型单价表：按每百万 Token 计价（USD），用于调用成本核算。

新增模型时在此登记；未登记的模型成本按 0 处理并打告警日志。
单价随供应商调价变动，请以官方价格页为准。
"""

PRICE_PER_MILLION: dict[str, dict[str, float]] = {
    # OpenAI
    "gpt-4o": {"input": 2.5, "output": 10.0},
    "gpt-4o-mini": {"input": 0.15, "output": 0.6},
    # DeepSeek
    "deepseek-chat": {"input": 0.27, "output": 1.1},
    "deepseek-reasoner": {"input": 0.55, "output": 2.19},
}
