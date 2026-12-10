# app/models/schemas.py
"""剩余的请求/响应 Pydantic 模型"""
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field




class ModelInfo(BaseModel):
    """单个模型的信息"""
    id: str
    name: str
    provider: str
    description: str


@dataclass(frozen=True)
class ModelConfig:
    supports_structured_output: bool
    structured_output_mode: Literal["json_schema", "json_object"] = "json_schema"


class ModelListResponse(BaseModel):
    """GET /models 的响应体"""
    models: list[ModelInfo]
    default: str = Field(description="默认使用的模型 ID")
    total: int = Field(description="可用模型总数")


class HealthResponse(BaseModel):
    """GET /health 的响应体"""
    status: Literal["healthy", "degraded"]
    version: str
    environment: str
    models_available: int
    uptime_seconds: int