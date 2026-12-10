import json
import logging
import time
import uuid
from typing import Any, Literal

from jsonschema import ValidationError, validate as validate_json_schema
from openai import AsyncOpenAI

from .protocol import Provider
from .. import config
from ..core.errors import GatewayError
from ..core.rate_limiter import get_limiter
from ..core.retry import (
    MAX_ATTEMPTS_PER_MODEL,
    error_code_for,
    is_retryable,
    sleep_backoff,
    to_gateway_error,
)
from ..models.request import LLMRequest
from ..models.usage import Usage
from ..models.model_config import ModelConfig
from ..orm.models import ModelSetting
from ..services.trace_service import record_trace

logger = logging.getLogger("llm_gateway")


class OpenAICompatibleProvider(Provider):
    """实现 OpenAI Compatible Adapter，集中处理供应商协议与认证细节。
    将 API Key 保留在 Gateway 内，业务 Agent 无需接触供应商密钥。
    """

    def _get_candidates(self) -> list[ModelSetting]:
        """返回默认候选链路：全局主模型 → 全局备用模型，按 id 去重。"""
        settings = config.get_settings()
        candidates: list[ModelSetting] = []
        seen: set[str] = set()
        for model_setting in (settings.get_primary_model, settings.get_backup_model):
            if model_setting and model_setting.id not in seen:
                seen.add(model_setting.id)
                candidates.append(model_setting)
        return candidates

    def _resolve_candidates(self, requested_model: str) -> list[ModelSetting]:
        """按请求中的 model 动态路由到对应模型组，无匹配时回退默认主备链路。"""
        matched = config.get_settings().resolve_candidates(requested_model)
        return matched or self._get_candidates()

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

    @staticmethod
    def _parse_completion(
        completion: Any, response_schema: dict[str, Any] | None
    ) -> tuple[str, Usage]:
        """校验非流式 Chat 响应结构，并在提供 Schema 时校验输出 JSON 是否合规。"""
        choices = getattr(completion, "choices", None)
        if not choices:
            raise GatewayError("INVALID_UPSTREAM_RESPONSE", "上游响应缺少 choices", 502)
        message = getattr(choices[0], "message", None)
        content = getattr(message, "content", None)
        if content is None:
            raise GatewayError("INVALID_UPSTREAM_RESPONSE", "上游响应缺少 message.content", 502)
        raw_usage = getattr(completion, "usage", None)
        usage = Usage(
            input_tokens=getattr(raw_usage, "prompt_tokens", 0) if raw_usage else 0,
            output_tokens=getattr(raw_usage, "completion_tokens", 0) if raw_usage else 0,
        )
        if response_schema is not None:
            OpenAICompatibleProvider._validate_schema(content, response_schema)
        return content, usage

    @staticmethod
    def _validate_schema(content: str, response_schema: dict[str, Any]) -> None:
        """校验模型输出既是合法 JSON，又满足调用方给出的 JSON Schema。"""
        try:
            payload = json.loads(content)
        except json.JSONDecodeError as exc:
            raise GatewayError(
                "INVALID_JSON_OUTPUT", f"模型输出不是合法 JSON：{exc.msg}", 502
            ) from exc
        try:
            validate_json_schema(payload, response_schema)
        except ValidationError as exc:
            raise GatewayError(
                "SCHEMA_VALIDATION_FAILED",
                f"模型输出不符合 response_schema：{exc.message}",
                502,
            ) from exc

    def _trace(
        self,
        request_id: str,
        request: LLMRequest,
        *,
        attempt: int,
        status: Literal["success", "failed"],
        actual_model: str | None = None,
        usage: Usage | None = None,
        started: float | None = None,
        error_code: str | None = None,
        first_token_ms: int | None = None,
    ) -> None:
        """补齐请求级公共字段，调用处只传本次尝试的差异信息。"""
        record_trace(
            request_id=request_id,
            requested_model=request.model,
            actual_model=actual_model,
            prompt=request.prompt,
            usage=usage or Usage(input_tokens=0, output_tokens=0),
            latency_ms=0 if started is None else int((time.perf_counter() - started) * 1000),
            first_token_ms=first_token_ms,
            attempts=attempt,
            status=status,
            error_code=error_code,
        )

    def _record_rate_limited(self, request_id: str, request: LLMRequest) -> None:
        """所有候选模型都被限流时留痕，便于与真实失败区分。"""
        self._trace(request_id, request, attempt=0, status="failed", error_code="RATE_LIMITED")

    async def complete(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, str, Usage]:
        """将统一请求转换为 OpenAI Compatible 调用，隔离厂商协议差异。"""
        candidates = self._resolve_candidates(request.model)
        request_id = uuid.uuid4().hex
        if not candidates:
            self._trace(
                request_id, request, attempt=0, status="failed", error_code="MODEL_NOT_CONFIGURED"
            )
            raise GatewayError("MODEL_NOT_CONFIGURED", "未配置主模型，无法完成调用")
        total_attempt = 0
        last_exc: Exception | None = None
        for model_setting in candidates:
            for model_attempt in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
                limiter = get_limiter(model_setting)
                if not limiter.try_acquire():
                    # 单模型触发限流：不排队也不重试，直接让候选链上的下一个模型顶上
                    logger.warning(
                        "model_rate_limited model=%s policy=%s",
                        model_setting.model_name,
                        limiter.policy,
                    )
                    break
                total_attempt += 1
                client, model_name = self._build_client(model_setting)
                started = time.perf_counter()
                usage = Usage(input_tokens=0, output_tokens=0)
                try:
                    completion = await client.chat.completions.create(
                        **self._build_request_data(
                            request, model_name, model_config, response_schema, timeout_seconds
                        )
                    )
                    content, usage = self._parse_completion(completion, response_schema)
                except Exception as exc:
                    last_exc = exc
                    self._trace(
                        request_id,
                        request,
                        attempt=total_attempt,
                        status="failed",
                        actual_model=model_name,
                        usage=usage,
                        started=started,
                        error_code=error_code_for(exc),
                    )
                    if not is_retryable(exc):
                        raise to_gateway_error(exc) or exc
                    if model_attempt < MAX_ATTEMPTS_PER_MODEL:
                        # 同一模型可重试错误：指数退避后再试，耗尽后才切换备用模型
                        await sleep_backoff(model_attempt)
                        continue
                    break
                finally:
                    # 成功或失败都归还并发名额，并按实际消耗登记 TPM
                    limiter.release(usage.input_tokens + usage.output_tokens)
                self._trace(
                    request_id,
                    request,
                    attempt=total_attempt,
                    status="success",
                    actual_model=model_name,
                    usage=usage,
                    started=started,
                )
                return model_name, content, usage
        if last_exc is not None:
            # 已产生真实调用失败时保留原始异常，避免被误报为限流
            raise to_gateway_error(last_exc) or last_exc
        self._record_rate_limited(request_id, request)
        raise GatewayError("RATE_LIMITED", "所有候选模型均已触发限流，请稍后重试", 429)

    async def stream(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ):
        """逐块读取上游响应，为 Gateway 的实时流式代理提供标准增量文本。"""
        candidates = self._resolve_candidates(request.model)
        request_id = uuid.uuid4().hex
        if not candidates:
            self._trace(
                request_id, request, attempt=0, status="failed", error_code="MODEL_NOT_CONFIGURED"
            )
            raise GatewayError("MODEL_NOT_CONFIGURED", "未配置主模型，无法完成调用")
        yielded_any = False
        total_attempt = 0
        last_exc: Exception | None = None
        for model_setting in candidates:
            for model_attempt in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
                limiter = get_limiter(model_setting)
                if not limiter.try_acquire():
                    logger.warning(
                        "model_rate_limited model=%s policy=%s",
                        model_setting.model_name,
                        limiter.policy,
                    )
                    break
                total_attempt += 1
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
                        choices = getattr(chunk, "choices", None) or []
                        choice = choices[0] if choices else None
                        content = getattr(getattr(choice, "delta", None), "content", None)
                        if content:
                            # 只记录首个 token 的耗时，用于衡量首字延迟
                            if first_token_ms is None:
                                first_token_ms = int((time.perf_counter() - started) * 1000)
                            yield content
                            yielded_any = True
                except Exception as exc:
                    last_exc = exc
                    self._trace(
                        request_id,
                        request,
                        attempt=total_attempt,
                        status="failed",
                        actual_model=model_name,
                        usage=usage,
                        started=started,
                        error_code=error_code_for(exc),
                        first_token_ms=first_token_ms,
                    )
                    # 已向客户端输出内容后断流不再重试，避免重复推送
                    if yielded_any or not is_retryable(exc):
                        raise to_gateway_error(exc) or exc
                    if model_attempt < MAX_ATTEMPTS_PER_MODEL:
                        await sleep_backoff(model_attempt)
                        continue
                    break
                finally:
                    # 流结束时（含客户端提前断开）归还并发，按已收集用量登记 TPM
                    limiter.release(usage.input_tokens + usage.output_tokens)
                if not yielded_any:
                    # 流正常结束却没有任何增量内容，视为上游响应结构异常
                    self._trace(
                        request_id,
                        request,
                        attempt=total_attempt,
                        status="failed",
                        actual_model=model_name,
                        usage=usage,
                        started=started,
                        error_code="INVALID_UPSTREAM_RESPONSE",
                    )
                    raise GatewayError(
                        "INVALID_UPSTREAM_RESPONSE", "上游流式响应未返回任何内容", 502
                    )
                self._trace(
                    request_id,
                    request,
                    attempt=total_attempt,
                    status="success",
                    actual_model=model_name,
                    usage=usage,
                    started=started,
                    first_token_ms=first_token_ms,
                )
                return
        if last_exc is not None:
            raise to_gateway_error(last_exc) or last_exc
        self._record_rate_limited(request_id, request)
        raise GatewayError("RATE_LIMITED", "所有候选模型均已触发限流，请稍后重试", 429)

    @staticmethod
    def _build_responses_request(
        request: LLMRequest,
        model_name: str,
        model_config: ModelConfig,
        response_schema: dict[str, Any] | None,
        timeout_seconds: float,
    ) -> dict[str, Any]:
        """构建 Responses API 请求体，input 直接复用统一的 Message 结构。"""
        input_items: list[dict[str, Any]] = [message.model_dump() for message in request.messages]
        request_data: dict[str, Any] = {
            "model": model_name,
            "input": input_items,
            "timeout": timeout_seconds,
        }
        if response_schema is not None:
            if model_config.structured_output_mode == "json_schema":
                # Responses API 用 text.format 承载结构化输出约束
                request_data["text"] = {
                    "format": {
                        "type": "json_schema",
                        "name": "agent_response",
                        "strict": True,
                        "schema": response_schema,
                    }
                }
            else:
                request_data["text"] = {"format": {"type": "json_object"}}
                request_data["input"] = [
                    {
                        "role": "system",
                        "content": (
                            "只返回一个合法 JSON 对象，必须严格符合下列 JSON Schema，"
                            "不要返回 Markdown 或额外文字："
                            f"{json.dumps(response_schema, ensure_ascii=False)}"
                        ),
                    },
                    *input_items,
                ]
        return request_data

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
        """Responses API 的用量字段是 input_tokens / output_tokens。"""
        if raw_usage is None:
            return Usage(input_tokens=0, output_tokens=0)
        return Usage(
            input_tokens=getattr(raw_usage, "input_tokens", 0) or 0,
            output_tokens=getattr(raw_usage, "output_tokens", 0) or 0,
        )

    async def complete_responses(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, str, Usage]:
        """非流式调用 Responses API，返回结构与 complete 保持一致。"""
        candidates = self._resolve_candidates(request.model)
        request_id = uuid.uuid4().hex
        if not candidates:
            self._trace(
                request_id, request, attempt=0, status="failed", error_code="MODEL_NOT_CONFIGURED"
            )
            raise GatewayError("MODEL_NOT_CONFIGURED", "未配置主模型，无法完成调用")
        total_attempt = 0
        last_exc: Exception | None = None
        for model_setting in candidates:
            for model_attempt in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
                limiter = get_limiter(model_setting)
                if not limiter.try_acquire():
                    logger.warning(
                        "model_rate_limited model=%s policy=%s",
                        model_setting.model_name,
                        limiter.policy,
                    )
                    break
                total_attempt += 1
                client, model_name = self._build_client(model_setting)
                started = time.perf_counter()
                usage = Usage(input_tokens=0, output_tokens=0)
                try:
                    response = await client.responses.create(
                        **self._build_responses_request(
                            request, model_name, model_config, response_schema, timeout_seconds
                        )
                    )
                    content = self._extract_responses_text(response)
                    if not content:
                        raise GatewayError(
                            "INVALID_UPSTREAM_RESPONSE", "上游 Responses 响应缺少输出文本", 502
                        )
                    usage = self._extract_responses_usage(getattr(response, "usage", None))
                    if response_schema is not None:
                        self._validate_schema(content, response_schema)
                except Exception as exc:
                    last_exc = exc
                    self._trace(
                        request_id,
                        request,
                        attempt=total_attempt,
                        status="failed",
                        actual_model=model_name,
                        usage=usage,
                        started=started,
                        error_code=error_code_for(exc),
                    )
                    if not is_retryable(exc):
                        raise to_gateway_error(exc) or exc
                    if model_attempt < MAX_ATTEMPTS_PER_MODEL:
                        await sleep_backoff(model_attempt)
                        continue
                    break
                finally:
                    # 与 chat 链路一致：无论成败都归还并发并按实际用量登记 TPM
                    limiter.release(usage.input_tokens + usage.output_tokens)
                self._trace(
                    request_id,
                    request,
                    attempt=total_attempt,
                    status="success",
                    actual_model=model_name,
                    usage=usage,
                    started=started,
                )
                return model_name, content, usage
        if last_exc is not None:
            raise to_gateway_error(last_exc) or last_exc
        self._record_rate_limited(request_id, request)
        raise GatewayError("RATE_LIMITED", "所有候选模型均已触发限流，请稍后重试", 429)

    async def stream_responses(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ):
        """流式调用 Responses API，按 response.output_text.delta 事件产出增量文本。"""
        candidates = self._resolve_candidates(request.model)
        request_id = uuid.uuid4().hex
        if not candidates:
            self._trace(
                request_id, request, attempt=0, status="failed", error_code="MODEL_NOT_CONFIGURED"
            )
            raise GatewayError("MODEL_NOT_CONFIGURED", "未配置主模型，无法完成调用")
        yielded_any = False
        total_attempt = 0
        last_exc: Exception | None = None
        for model_setting in candidates:
            for model_attempt in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
                limiter = get_limiter(model_setting)
                if not limiter.try_acquire():
                    logger.warning(
                        "model_rate_limited model=%s policy=%s",
                        model_setting.model_name,
                        limiter.policy,
                    )
                    break
                total_attempt += 1
                client, model_name = self._build_client(model_setting)
                started = time.perf_counter()
                usage = Usage(input_tokens=0, output_tokens=0)
                first_token_ms: int | None = None
                saw_completed = False
                try:
                    response = await client.responses.create(
                        **self._build_responses_request(
                            request, model_name, model_config, response_schema, timeout_seconds
                        ),
                        stream=True,
                    )
                    async for event in response:
                        event_type = getattr(event, "type", "")
                        if not event_type:
                            raise GatewayError(
                                "INVALID_UPSTREAM_RESPONSE", "上游流式事件缺少 type 字段", 502
                            )
                        if event_type == "response.output_text.delta":
                            delta = getattr(event, "delta", "") or ""
                            if not delta:
                                continue
                            if first_token_ms is None:
                                first_token_ms = int((time.perf_counter() - started) * 1000)
                            yield delta
                            yielded_any = True
                        elif event_type == "response.completed":
                            # 流结束时最后一个事件携带完整用量
                            saw_completed = True
                            completed = getattr(event, "response", None)
                            usage = self._extract_responses_usage(
                                getattr(completed, "usage", None)
                            )
                        else:
                            # 其它生命周期事件（created / in_progress 等）不属于异常
                            logger.debug("responses_event_ignored type=%s", event_type)
                except Exception as exc:
                    last_exc = exc
                    self._trace(
                        request_id,
                        request,
                        attempt=total_attempt,
                        status="failed",
                        actual_model=model_name,
                        usage=usage,
                        started=started,
                        error_code=error_code_for(exc),
                        first_token_ms=first_token_ms,
                    )
                    if yielded_any or not is_retryable(exc):
                        raise to_gateway_error(exc) or exc
                    if model_attempt < MAX_ATTEMPTS_PER_MODEL:
                        await sleep_backoff(model_attempt)
                        continue
                    break
                finally:
                    # 流结束或客户端断开时归还并发，并按已收集用量登记 TPM
                    limiter.release(usage.input_tokens + usage.output_tokens)
                if not saw_completed or not yielded_any:
                    # 未收到完成事件或没有任何增量，说明流被截断或协议异常
                    error_detail = (
                        "上游流式响应缺少 response.completed，可能被中断"
                        if not saw_completed
                        else "上游流式响应未返回任何内容"
                    )
                    self._trace(
                        request_id,
                        request,
                        attempt=total_attempt,
                        status="failed",
                        actual_model=model_name,
                        usage=usage,
                        started=started,
                        error_code="INVALID_UPSTREAM_RESPONSE",
                        first_token_ms=first_token_ms,
                    )
                    raise GatewayError("INVALID_UPSTREAM_RESPONSE", error_detail, 502)
                self._trace(
                    request_id,
                    request,
                    attempt=total_attempt,
                    status="success",
                    actual_model=model_name,
                    usage=usage,
                    started=started,
                    first_token_ms=first_token_ms,
                )
                return
        if last_exc is not None:
            raise to_gateway_error(last_exc) or last_exc
        self._record_rate_limited(request_id, request)
        raise GatewayError("RATE_LIMITED", "所有候选模型均已触发限流，请稍后重试", 429)
