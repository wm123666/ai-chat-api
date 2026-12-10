from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .usage import Usage


class LLMResponse(BaseModel):
    """统一模型调用结果，并作为 FastAPI 响应出口的 Pydantic 校验契约。"""
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(..., description="响应 ID")
    model: str = Field(..., description="使用的模型")
    content: str = Field(..., description="助手的回复内容")
    usage: Usage = Field(
        default_factory=lambda: Usage(input_tokens=0, output_tokens=0),
        description="Token 使用情况: {input_tokens, output_tokens}",
    )
    parsed: dict[str, Any] | list[Any] | None = None
    latency_ms: int = Field(default=0, ge=0, description="响应延迟时间（毫秒）")
    attempts: int = Field(default=1, ge=1, description="尝试次数")
