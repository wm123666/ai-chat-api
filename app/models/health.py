"""健康检查相关的响应模型。"""

from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """GET /health 的响应体。"""

    status: Literal["healthy", "degraded"]
    version: str
    environment: str
    models_available: int
    uptime_seconds: int
