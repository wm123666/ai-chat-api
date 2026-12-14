class GatewayError(Exception):
    """将内部错误标准化为可安全暴露给调用方的稳定错误码和 HTTP 状态。"""
    def __init__(
        self,
        code: str,
        message: str,
        status_code: int = 502,
        *,
        finish_reason: str | None = None,
    ) -> None:
        self.code = code
        self.message = message
        self.status_code = status_code
        # 上游流式响应的原始结束原因；仅当错误由 finish_reason 归因时携带
        self.finish_reason = finish_reason
        super().__init__(message)