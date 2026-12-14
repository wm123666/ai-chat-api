from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from .usage import Usage


class LLMResponse(BaseModel):
    """统一模型调用结果，并作为 FastAPI 响应出口的 Pydantic 校验契约。"""
    model_config = ConfigDict(extra="forbid")
    request_id: str = Field(..., description="请求级 ID，与审计账本、统计查询一致")
    model: str = Field(..., description="使用的模型")
    content: str = Field(..., description="助手的回复内容")
    usage: Usage = Field(
        default_factory=Usage,
        description="Token 使用情况；未知分类为 null，cached/reasoning 为上游细分口径",
    )
    parsed: dict[str, Any] | list[Any] | None = None
    latency_ms: int = Field(default=0, ge=0, description="响应延迟时间（毫秒）")
    attempts: int = Field(default=1, ge=1, description="尝试次数")
