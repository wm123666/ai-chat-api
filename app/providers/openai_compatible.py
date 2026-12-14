import json
import logging
from typing import Any

from jsonschema import ValidationError, validate as validate_json_schema
from openai import AsyncOpenAI

from .protocol import Provider, ResponsesCapable, StreamSink
from ..core.errors import GatewayError
from ..models.model_config import ModelConfig
from ..models.model_target import ModelTarget
from ..models.request import LLMRequest, StructuredOutput
from ..models.usage import Usage

logger = logging.getLogger("llm_gateway")


class OpenAICompatibleProvider(Provider, ResponsesCapable):
    """OpenAI 兼容协议传输适配器。

    只负责把统一请求翻译成 OpenAI 协议（Chat Completions / Responses）并校验返回结构，
    候选路由、限流、退避重试、审计统一由 `LLMGateway` 编排。
    SDK 客户端按鉴权参数缓存在实例内，避免每次调用重建连接池。
    """

    def __init__(self) -> None:
        self._clients: dict[tuple[Any, ...], AsyncOpenAI] = {}

    # ------------------------------------------------------------------ #
    # 客户端与请求体构建
    # ------------------------------------------------------------------ #
    def _build_client(self, target: ModelTarget) -> tuple[AsyncOpenAI, str]:
        """按模型配置取（或创建）SDK 客户端，max_retries=0 由网关层统一控制重试。"""
        key = (
            target.base_url,
            target.api_key,
            target.provider,
            repr(sorted((target.extra_params or {}).items())),
        )
        client = self._clients.get(key)
        if client is None:
            client = self._create_client(target)
            self._clients[key] = client
        return client, target.model_name

    def _create_client(self, target: ModelTarget) -> AsyncOpenAI:
        """创建 OpenAI 兼容客户端；子类可覆写以支持不同的鉴权方式。"""
        kwargs: dict[str, Any] = {
            "api_key": target.api_key,
            "base_url": target.base_url,
            "max_retries": 0,
        }
        headers = self._default_headers(target)
        if headers:
            kwargs["default_headers"] = headers
        return AsyncOpenAI(**kwargs)

    @staticmethod
    def _default_headers(target: ModelTarget) -> dict[str, str] | None:
        """允许通过 extra_params.default_headers 注入供应商自定义请求头。"""
        headers = (target.extra_params or {}).get("default_headers")
        return headers if isinstance(headers, dict) and headers else None

    @staticmethod
    def _ensure_structured_supported(model_config: ModelConfig) -> None:
        """被要求结构化输出但模型未声明该能力时，在上游调用前快速失败。"""
        if not model_config.supports_structured_output:
            raise GatewayError(
                "STRUCTURED_OUTPUT_UNSUPPORTED",
                "当前模型未声明支持结构化输出",
                400,
            )

    @classmethod
    def _build_request_data(
        cls,
        request: LLMRequest,
        model_name: str,
        model_config: ModelConfig,
        output: StructuredOutput | None,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """构建 Chat Completions 请求体，模型名随候选模型切换。"""
        request_data: dict[str, Any] = {
            "model": model_name,
            "messages": [message.model_dump() for message in request.messages],
            "timeout": timeout_seconds,
        }
        if output is None:
            return request_data
        cls._ensure_structured_supported(model_config)
        if output.mode == "json_schema":
            request_data["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": output.name,
                    "strict": output.strict,
                    "schema": output.schema,
                },
            }
        else:
            request_data["response_format"] = {"type": "json_object"}
        return request_data

    @classmethod
    def _build_responses_request(
        cls,
        request: LLMRequest,
        model_name: str,
        model_config: ModelConfig,
        output: StructuredOutput | None,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """构建 Responses API 请求体，input 直接复用统一的 Message 结构。"""
        input_items: list[dict[str, Any]] = [message.model_dump() for message in request.messages]
        request_data: dict[str, Any] = {
            "model": model_name,
            "input": input_items,
            "timeout": timeout_seconds,
        }
        if output is None:
            return request_data
        cls._ensure_structured_supported(model_config)
        if output.mode == "json_schema":
            # Responses API 用 text.format 承载结构化输出约束
            request_data["text"] = {
                "format": {
                    "type": "json_schema",
                    "name": output.name,
                    "strict": output.strict,
                    "schema": output.schema,
                }
            }
        else:
            request_data["text"] = {"format": {"type": "json_object"}}
        return request_data

    # ------------------------------------------------------------------ #
    # 响应结构与 Schema 校验
    # ------------------------------------------------------------------ #
    @staticmethod
    def _extract_chat_usage(raw_usage: Any) -> Usage:
        """提取 Chat Completions 用量，并保留上游的 cached / reasoning 分类。

        上游没有返回 usage 或某个字段缺失时保留 `None`（未知），
        不能按 0 处理，否则账本会把缺失数据误记成真实消耗。
        """
        if raw_usage is None:
            return Usage()
        prompt_details = getattr(raw_usage, "prompt_tokens_details", None)
        completion_details = getattr(raw_usage, "completion_tokens_details", None)
        return Usage(
            input_tokens=getattr(raw_usage, "prompt_tokens", None),
            output_tokens=getattr(raw_usage, "completion_tokens", None),
            cached_tokens=(
                getattr(prompt_details, "cached_tokens", None) if prompt_details else None
            ),
            reasoning_tokens=(
                getattr(completion_details, "reasoning_tokens", None)
                if completion_details
                else None
            ),
        )

    @staticmethod
    def _parse_completion(
        completion: Any, output: StructuredOutput | None
    ) -> tuple[str, Usage]:
        """校验非流式 Chat 响应结构，并在给出 Schema 时校验输出 JSON 是否合规。"""
        choices = getattr(completion, "choices", None)
        if not choices:
            raise GatewayError("INVALID_UPSTREAM_RESPONSE", "上游响应缺少 choices", 502)
        message = getattr(choices[0], "message", None)
        content = getattr(message, "content", None)
        if content is None:
            raise GatewayError("INVALID_UPSTREAM_RESPONSE", "上游响应缺少 message.content", 502)
        usage = OpenAICompatibleProvider._extract_chat_usage(
            getattr(completion, "usage", None)
        )
        if output is not None and output.schema is not None:
            OpenAICompatibleProvider._validate_schema(content, output.schema)
        return content, usage

    @staticmethod
    def _validate_schema(content: str, schema: dict[str, Any]) -> None:
        """校验模型输出既是合法 JSON，又满足调用方给出的 JSON Schema。"""
        try:
            payload = json.loads(content)
        except json.JSONDecodeError as exc:
            raise GatewayError(
                "INVALID_JSON_OUTPUT", f"模型输出不是合法 JSON：{exc.msg}", 502
            ) from exc
        try:
            validate_json_schema(payload, schema)
        except ValidationError as exc:
            raise GatewayError(
                "SCHEMA_VALIDATION_FAILED",
                f"模型输出不符合指定 JSON Schema：{exc.message}",
                502,
            ) from exc

    @staticmethod
    def _extract_responses_text(response: Any) -> str:
        """优先用 SDK 的 output_text 快捷属性，缺失时回退解析 output 结构。"""
        text = getattr(response, "output_text", None)
        if text:
            return text
        parts: list[str] = []
        for item in getattr(response, "output", None) or []:
            for content in getattr(item, "content", None) or []:
                if getattr(content, "type", None) == "output_text":
                    parts.append(getattr(content, "text", "") or "")
        return "".join(parts)

    @staticmethod
    def _extract_responses_usage(raw_usage: Any) -> Usage:
        """Responses API 的用量字段是 input_tokens / output_tokens，并保留细分分类。"""
        if raw_usage is None:
            return Usage()
        input_details = getattr(raw_usage, "input_tokens_details", None)
        output_details = getattr(raw_usage, "output_tokens_details", None)
        return Usage(
            input_tokens=getattr(raw_usage, "input_tokens", None),
            output_tokens=getattr(raw_usage, "output_tokens", None),
            cached_tokens=(
                getattr(input_details, "cached_tokens", None) if input_details else None
            ),
            reasoning_tokens=(
                getattr(output_details, "reasoning_tokens", None) if output_details else None
            ),
        )

    @staticmethod
    def _map_incomplete_reason(reason: str | None) -> str:
        """把 Responses 的 incomplete_details.reason 归一化为 Chat 风格的 finish_reason。"""
        if reason in ("max_output_tokens", "max_tokens"):
            return "length"
        return reason or "incomplete"

    # ------------------------------------------------------------------ #
    # 传输接口实现
    # ------------------------------------------------------------------ #
    async def complete(
        self,
        request: LLMRequest,
        target: ModelTarget,
        model_config: ModelConfig,
        timeout_seconds: float,
        output: StructuredOutput | None,
    ) -> tuple[str, Usage]:
        client, model_name = self._build_client(target)
        completion = await client.chat.completions.create(
            **self._build_request_data(
                request, model_name, model_config, output, timeout_seconds
            )
        )
        return self._parse_completion(completion, output)

    async def stream(
        self,
        request: LLMRequest,
        target: ModelTarget,
        model_config: ModelConfig,
        timeout_seconds: float,
        output: StructuredOutput | None,
        sink: StreamSink,
    ):
        client, model_name = self._build_client(target)
        # 与非流式共用请求体构建，避免两套翻译逻辑随协议演进漂移
        request_data = self._build_request_data(
            request, model_name, model_config, output, timeout_seconds
        )
        request_data["stream"] = True
        response = await client.chat.completions.create(**request_data)
        async for chunk in response:
            raw_usage = getattr(chunk, "usage", None)
            if raw_usage is not None:
                sink.usage = self._extract_chat_usage(raw_usage)
            choices = getattr(chunk, "choices", None) or []
            choice = choices[0] if choices else None
            if choice is not None:
                # 记录上游结束原因（stop / length / content_filter 等），
                # 网关据此区分成功、截断与失败终态
                finish_reason = getattr(choice, "finish_reason", None)
                if finish_reason:
                    sink.finish_reason = finish_reason
            content = getattr(getattr(choice, "delta", None), "content", None)
            if content:
                yield content

    async def complete_responses(
        self,
        request: LLMRequest,
        target: ModelTarget,
        model_config: ModelConfig,
        timeout_seconds: float,
        output: StructuredOutput | None,
    ) -> tuple[str, Usage]:
        client, model_name = self._build_client(target)
        response = await client.responses.create(
            **self._build_responses_request(
                request, model_name, model_config, output, timeout_seconds
            )
        )
        content = self._extract_responses_text(response)
        if not content:
            raise GatewayError(
                "INVALID_UPSTREAM_RESPONSE", "上游 Responses 响应缺少输出文本", 502
            )
        usage = self._extract_responses_usage(getattr(response, "usage", None))
        if output is not None and output.schema is not None:
            self._validate_schema(content, output.schema)
        return content, usage

    async def stream_responses(
        self,
        request: LLMRequest,
        target: ModelTarget,
        model_config: ModelConfig,
        timeout_seconds: float,
        output: StructuredOutput | None,
        sink: StreamSink,
    ):
        client, model_name = self._build_client(target)
        response = await client.responses.create(
            **self._build_responses_request(
                request, model_name, model_config, output, timeout_seconds
            ),
            stream=True,
        )
        saw_terminal = False
        async for event in response:
            event_type = getattr(event, "type", "")
            if not event_type:
                raise GatewayError(
                    "INVALID_UPSTREAM_RESPONSE", "上游流式事件缺少 type 字段", 502
                )
            if event_type == "response.output_text.delta":
                delta = getattr(event, "delta", "") or ""
                if delta:
                    yield delta
            elif event_type == "response.completed":
                # 正常结束：终态事件携带完整用量与结束原因
                saw_terminal = True
                completed = getattr(event, "response", None)
                sink.usage = self._extract_responses_usage(getattr(completed, "usage", None))
                sink.finish_reason = "stop"
            elif event_type == "response.incomplete":
                # 输出未完整结束（如达到 max_output_tokens 或触发内容过滤）
                saw_terminal = True
                incomplete = getattr(event, "response", None)
                sink.usage = self._extract_responses_usage(getattr(incomplete, "usage", None))
                details = getattr(incomplete, "incomplete_details", None)
                sink.finish_reason = self._map_incomplete_reason(
                    getattr(details, "reason", None)
                )
            elif event_type in ("response.failed", "error"):
                # 上游明确以失败状态结束，交由网关归一化为失败终态
                saw_terminal = True
                sink.finish_reason = "failed"
            else:
                # 其它生命周期事件（created / in_progress 等）不属于异常
                logger.debug("responses_event_ignored type=%s", event_type)
        if not saw_terminal:
            raise GatewayError(
                "INVALID_UPSTREAM_RESPONSE",
                "上游流式响应缺少终态事件（response.completed / response.incomplete），可能被中断",
                502,
            )
