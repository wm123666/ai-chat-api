import json
import os
import time
import uuid
from typing import Any

from openai import AsyncOpenAI

from .protocol import Provider
from .. import config
from ..core.errors import GatewayError
from ..models.message import Message
from ..models.request import LLMRequest
from ..models.usage import Usage
from ..models.schemas import ModelConfig
from ..services.trace_service import record_trace



class OpenAICompatibleProvider(Provider):
    """实现 OpenAI Compatible Adapter，集中处理供应商协议与认证细节。
    将 API Key 保留在 Gateway 内，业务 Agent 无需接触供应商密钥。
    """

    def create_client(self) -> tuple[AsyncOpenAI, str]:
        primary_model = config.get_settings().get_primary_model
        if primary_model:
            return AsyncOpenAI(api_key=primary_model.api_key, base_url=primary_model.base_url, max_retries=0),primary_model.model_name
        return None,None



    async def complete(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, str, Usage]:
        """将统一请求转换为 OpenAI Compatible 调用，隔离厂商协议差异。"""
        client, model_name = self.create_client()
        request_id = uuid.uuid4().hex
        if client is None:
            record_trace(
                request_id=request_id,
                requested_model=request.model,
                actual_model=None,
                prompt=request.prompt,
                usage=Usage(input_tokens=0, output_tokens=0),
                latency_ms=0,
                attempts=1,
                status="failed",
                error_code="MODEL_NOT_CONFIGURED",
            )
            raise GatewayError("MODEL_NOT_CONFIGURED", "未配置主模型，无法完成调用")
        messages = request.messages
        request_data: dict[str, Any] = {
            "model": model_name,
            "messages": [message.model_dump() for message in messages],
            "timeout": timeout_seconds,
        }
        if response_schema is not None:
            if model_config.structured_output_mode == "json_schema":
                request_data["response_format"] = {
                    "type": "json_schema",
                    "json_schema": {
                        "name": "agent_response",
                        "strict": True,
                        "schema": response_schema,
                    },
                }
            else:
                request_data["response_format"] = {"type": "json_object"}
                request_data["messages"] = [
                    {
                        "role": "system",
                        "content": (
                            "只返回一个合法 JSON 对象，必须严格符合下列 JSON Schema，"
                            "不要返回 Markdown 或额外文字："
                            f"{json.dumps(response_schema, ensure_ascii=False)}"
                        ),
                    },
                    *request_data["messages"],
                ]


        started = time.perf_counter()
        try:
            completion = await client.chat.completions.create(**request_data)
        except Exception as exc:
            record_trace(
                request_id=request_id,
                requested_model=request.model,
                actual_model=model_name,
                prompt=request.prompt,
                usage=Usage(input_tokens=0, output_tokens=0),
                latency_ms=int((time.perf_counter() - started) * 1000),
                attempts=1,
                status="failed",
                error_code=exc.__class__.__name__,
            )
            raise
        content = completion.choices[0].message.content or ""
        raw_usage = completion.usage
        usage = Usage(
            input_tokens=raw_usage.prompt_tokens if raw_usage else 0,
            output_tokens=raw_usage.completion_tokens if raw_usage else 0,
        )
        record_trace(
            request_id=request_id,
            requested_model=request.model,
            actual_model=model_name,
            prompt=request.prompt,
            usage=usage,
            latency_ms=int((time.perf_counter() - started) * 1000),
            attempts=1,
            status="success",
        )
        return model_name, content, usage

    async def stream(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ):
        """逐块读取上游响应，为 Gateway 的实时流式代理提供标准增量文本。"""
        client, model_name = self.create_client()
        request_id = uuid.uuid4().hex
        if client is None:
            record_trace(
                request_id=request_id,
                requested_model=request.model,
                actual_model=None,
                prompt=request.prompt,
                usage=Usage(input_tokens=0, output_tokens=0),
                latency_ms=0,
                attempts=1,
                status="failed",
                error_code="MODEL_NOT_CONFIGURED",
            )
            raise GatewayError("MODEL_NOT_CONFIGURED", "未配置主模型，无法完成调用")
        started = time.perf_counter()
        usage = Usage(input_tokens=0, output_tokens=0)
        try:
            response = await client.chat.completions.create(
                model=model_name,
                messages=[message.model_dump() for message in request.messages],
                stream=True,
                timeout=timeout_seconds,
            )
            async for chunk in response:
                raw_usage = getattr(chunk, "usage", None)
                if raw_usage is not None:
                    usage = Usage(
                        input_tokens=getattr(raw_usage, "prompt_tokens", 0) or 0,
                        output_tokens=getattr(raw_usage, "completion_tokens", 0) or 0,
                    )
                choice = chunk.choices[0] if chunk.choices else None
                if choice and choice.delta.content:
                    yield choice.delta.content
        except Exception as exc:
            record_trace(
                request_id=request_id,
                requested_model=request.model,
                actual_model=model_name,
                prompt=request.prompt,
                usage=usage,
                latency_ms=int((time.perf_counter() - started) * 1000),
                attempts=1,
                status="failed",
                error_code=exc.__class__.__name__,
            )
            raise
        record_trace(
            request_id=request_id,
            requested_model=request.model,
            actual_model=model_name,
            prompt=request.prompt,
            usage=usage,
            latency_ms=int((time.perf_counter() - started) * 1000),
            attempts=1,
            status="success",
        )