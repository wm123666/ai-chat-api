from collections.abc import AsyncIterator
from typing import Any, Protocol

from app.models.message import Message
from app.models.request import LLMRequest
from app.models.usage import Usage
from app.models.schemas import ModelConfig
from app.orm.schemas import ModelSetting


class Provider(Protocol):
    """规定供应商 Adapter 的统一接口，业务流程不依赖具体 SDK。"""
    async def complete(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, Usage]: ...

    async def stream(
        self,request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> AsyncIterator[str]: ...

    async def complete(
        self,
        config: ModelSetting,
        messages: list[Message],
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, Usage]: ...

    async def stream(
        self,
        config: ModelSetting,
        messages: list[Message],
        timeout_seconds: float,
    ) -> AsyncIterator[str]: ...