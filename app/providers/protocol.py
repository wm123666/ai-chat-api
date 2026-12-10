"""供应商 Adapter 的统一接口定义，业务流程不依赖具体 SDK。"""

from collections.abc import AsyncIterator
from typing import Any, Protocol

from app.models.model_config import ModelConfig
from app.models.request import LLMRequest
from app.models.usage import Usage


class Provider(Protocol):
    """OpenAI 兼容供应商需要实现的方法集合。

    每个方法都返回 `(实际模型名, 文本, 用量)` 或增量文本，
    主备切换、限流、审计等治理逻辑由具体实现内部完成。
    """

    async def complete(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, str, Usage]:
        """非流式调用 Chat Completions，返回 (模型名, 内容, 用量)。"""
        ...

    def stream(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> AsyncIterator[str]:
        """流式调用 Chat Completions，逐块产出增量文本。"""
        ...

    async def complete_responses(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, str, Usage]:
        """非流式调用 Responses API，返回 (模型名, 内容, 用量)。"""
        ...

    def stream_responses(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> AsyncIterator[str]:
        """流式调用 Responses API，逐块产出增量文本。"""
        ...
