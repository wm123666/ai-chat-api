import json
import os
import time
import uuid
from typing import Any

from openai import AsyncOpenAI

from .protocol import Provider
from .. import config
from ..core.errors import GatewayError
from ..core.retry import is_retryable
from ..models.message import Message
from ..models.request import LLMRequest
from ..models.usage import Usage
from ..models.schemas import ModelConfig
from ..orm.schemas import ModelSetting
from ..services.trace_service import record_trace



class OpenAICompatibleProvider(Provider):
    """实现 OpenAI Compatible Adapter，集中处理供应商协议与认证细节。
    将 API Key 保留在 Gateway 内，业务 Agent 无需接触供应商密钥。
    """

    def _get_candidates(self) -> list[ModelSetting]:
        """按主备顺序返回可用模型配置，主模型优先，备用模型兜底。"""
        settings = config.get_settings()
        candidates: list[ModelSetting] = []
        seen: set[str] = set()
        for model_setting in (settings.get_primary_model, settings.get_backup_model):
            if model_setting and model_setting.id not in seen:
                seen.add(model_setting.id)
                candidates.append(model_setting)
        return candidates

    @staticmethod
    def _build_client(model_setting: ModelSetting) -> tuple[AsyncOpenAI, str]:
        """按模型配置构建 SDK 客户端，max_retries=0 由网关层统一控制重试。"""
        client = AsyncOpenAI(
            api_key=model_setting.api_key,
            base_url=model_setting.base_url,
            max_retries=0,
        )
        return client, model_setting.model_name

    @staticmethod
    def _build_request_data(
        request: LLMRequest,
        model_name: str,
        model_config: ModelConfig,
        response_schema: dict[str, Any] | None,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """构建单次调用的请求体，模型名随候选模型切换。"""
        request_data: dict[str, Any] = {
            "model": model_name,
            "messages": [message.model_dump() for message in request.messages],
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
        return request_data



    async def complete(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, str, Usage]:
        """将统一请求转换为 OpenAI Compatible 调用，隔离厂商协议差异。"""
        candidates = self._get_candidates()
        request_id = uuid.uuid4().hex
        if not candidates:
            record_trace(
                request_id=request_id,
                requested_model=request.model,
                actual_model=None,
                prompt=request.prompt,
                usage=Usage(input_tokens=0, output_tokens=0),
                latency_ms=0,
                attempts=0,
                status="failed",
                error_code="MODEL_NOT_CONFIGURED",
            )
            raise GatewayError("MODEL_NOT_CONFIGURED", "未配置主模型，无法完成调用")
        for attempt, model_setting in enumerate(candidates, start=1):
            client, model_name = self._build_client(model_setting)
            started = time.perf_counter()
            try:
                completion = await client.chat.completions.create(
                    **self._build_request_data(
                        request, model_name, model_config, response_schema, timeout_seconds
                    )
                )
            except Exception as exc:
                record_trace(
                    request_id=request_id,
                    requested_model=request.model,
                    actual_model=model_name,
                    prompt=request.prompt,
                    usage=Usage(input_tokens=0, output_tokens=0),
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    attempts=attempt,
                    status="failed",
                    error_code=exc.__class__.__name__,
                )
                if not is_retryable(exc) or attempt >= len(candidates):
                    raise
                continue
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
                attempts=attempt,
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
        candidates = self._get_candidates()
        request_id = uuid.uuid4().hex
        if not candidates:
            record_trace(
                request_id=request_id,
                requested_model=request.model,
                actual_model=None,
                prompt=request.prompt,
                usage=Usage(input_tokens=0, output_tokens=0),
                latency_ms=0,
                attempts=0,
                status="failed",
                error_code="MODEL_NOT_CONFIGURED",
            )
            raise GatewayError("MODEL_NOT_CONFIGURED", "未配置主模型，无法完成调用")
        yielded_any = False
        for attempt, model_setting in enumerate(candidates, start=1):
            client, model_name = self._build_client(model_setting)
            started = time.perf_counter()
            usage = Usage(input_tokens=0, output_tokens=0)
            first_token_ms: int | None = None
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
                        # 只记录首个 token 的耗时，用于衡量首字延迟
                        if first_token_ms is None:
                            first_token_ms = int((time.perf_counter() - started) * 1000)
                        yield choice.delta.content
                        yielded_any = True
            except Exception as exc:
                record_trace(
                    request_id=request_id,
                    requested_model=request.model,
                    actual_model=model_name,
                    prompt=request.prompt,
                    usage=usage,
                    latency_ms=int((time.perf_counter() - started) * 1000),
                    first_token_ms=first_token_ms,
                    attempts=attempt,
                    status="failed",
                    error_code=exc.__class__.__name__,
                )
                if yielded_any or not is_retryable(exc) or attempt >= len(candidates):
                    raise
                continue
            record_trace(
                request_id=request_id,
                requested_model=request.model,
                actual_model=model_name,
                prompt=request.prompt,
                usage=usage,
                latency_ms=int((time.perf_counter() - started) * 1000),
                first_token_ms=first_token_ms,
                attempts=attempt,
                status="success",
            )
            return