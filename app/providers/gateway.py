"""LLM 网关编排层。

把与具体供应商协议无关的横切逻辑收敛到一处：

    request.model -> 候选链路解析 -> 按 provider 选适配器
                  -> 按模型限流 -> 指数退避重试 + 主备切换 -> 审计落库

适配器（`Provider`）只做单次传输，编排对所有适配器一视同仁，
因此接入新供应商只需实现传输协议并在注册表登记，无需改动本文件。
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import Any, AsyncIterator, Awaitable, Callable

from .. import config as _config
from ..core.errors import GatewayError
from ..core.rate_limiter import get_limiter
from ..core.retry import (
    MAX_ATTEMPTS_PER_MODEL,
    error_code_for,
    is_retryable,
    sleep_backoff,
    to_gateway_error,
)
from ..models.model_config import ModelConfig
from ..models.model_target import ModelTarget
from ..models.request import LLMRequest
from ..models.usage import Usage
from ..orm.models import ModelSetting
from ..services.trace_service import record_trace
from . import get_provider
from .protocol import Provider, ResponsesCapable, StreamSink

logger = logging.getLogger("llm_gateway")

# 传输层非流式操作签名：(adapter, target, model_config) -> awaitable (content, usage)
_NonStreamOp = Callable[[Provider, ModelTarget, ModelConfig], Awaitable[tuple[str, Usage]]]
# 流式操作签名：(adapter, target, model_config, sink) -> 异步文本迭代器
_StreamOp = Callable[[Provider, ModelTarget, ModelConfig, StreamSink], AsyncIterator[str]]


class LLMGateway:
    """模型调用的统一入口：动态路由 + 韧性治理 + 可观测性编排。"""

    def __init__(self) -> None:
        # 三个依赖点都留作实例属性，便于测试注入与未来替换（如缓存解析器）。
        self._resolve_candidates = self._default_resolve_candidates
        self._get_adapter = self._default_get_adapter
        self._get_limiter = get_limiter

    # ------------------------------------------------------------------ #
    # 依赖点默认实现
    # ------------------------------------------------------------------ #
    @staticmethod
    def _default_resolve_candidates(requested_model: str) -> list[ModelSetting]:
        """先按 model_group / model_name 匹配，无匹配回退全局主备链路。"""
        matched = _config.get_settings().resolve_candidates(requested_model)
        if matched:
            return matched
        # 未命中任何配置时静默换模型会让调用方误判，至少留下可检索的告警
        logger.warning("model_not_matched_fallback requested_model=%s", requested_model)
        settings = _config.get_settings()
        candidates: list[ModelSetting] = []
        seen: set[str] = set()
        for model_setting in (settings.get_primary_model, settings.get_backup_model):
            if model_setting and model_setting.id not in seen:
                seen.add(model_setting.id)
                candidates.append(model_setting)
        return candidates

    @staticmethod
    def _default_get_adapter(target: ModelTarget) -> Provider:
        """按候选模型声明的 provider 选择传输适配器，屏蔽厂商协议差异。"""
        return get_provider(target.provider)

    # ------------------------------------------------------------------ #
    # 审计
    # ------------------------------------------------------------------ #
    @staticmethod
    def _trace(
        request_id: str,
        request: LLMRequest,
        *,
        attempt: int,
        status: str,
        actual_model: str | None = None,
        usage: Usage | None = None,
        started: float | None = None,
        error_code: str | None = None,
        first_token_ms: int | None = None,
    ) -> None:
        record_trace(
            request_id=request_id,
            requested_model=request.model,
            actual_model=actual_model,
            prompt=request.prompt,
            usage=usage or Usage(input_tokens=0, output_tokens=0),
            latency_ms=0 if started is None else int((time.perf_counter() - started) * 1000),
            first_token_ms=first_token_ms,
            attempts=attempt,
            status=status,  # type: ignore[arg-type]
            error_code=error_code,
        )

    def _record_rate_limited(self, request_id: str, request: LLMRequest) -> None:
        self._trace(request_id, request, attempt=0, status="failed", error_code="RATE_LIMITED")

    # ------------------------------------------------------------------ #
    # 非流式编排（Chat / Responses 共用）
    # ------------------------------------------------------------------ #
    async def _run_non_stream(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        operation: _NonStreamOp,
        supports: Callable[[Provider], bool],
    ) -> tuple[str, str, Usage]:
        candidates = [
            ModelTarget.from_setting(setting)
            for setting in self._resolve_candidates(request.model)
        ]
        request_id = uuid.uuid4().hex
        if not candidates:
            self._trace(
                request_id, request, attempt=0, status="failed", error_code="MODEL_NOT_CONFIGURED"
            )
            raise GatewayError("MODEL_NOT_CONFIGURED", "未配置主模型，无法完成调用")

        total_attempt = 0
        last_exc: Exception | None = None
        ran_any_attempt = False
        unsupported_skipped = False
        rate_limited = False

        for target in candidates:
            try:
                adapter = self._get_adapter(target)
            except GatewayError as exc:
                # 单个候选的适配器不可用不应中断整条候选链，记录后继续尝试下一个
                last_exc = exc
                self._trace(
                    request_id,
                    request,
                    attempt=0,
                    status="failed",
                    actual_model=target.model_name,
                    error_code=exc.code,
                )
                continue
            if not supports(adapter):
                # 当前候选模型的适配器不支持该调用方式，交由候选链上其它模型兜底
                unsupported_skipped = True
                continue
            effective_config = ModelConfig.from_extra_params(target.extra_params, model_config)
            for model_attempt in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
                limiter = self._get_limiter(target)
                if not limiter.try_acquire():
                    # 单模型触发限流：不排队也不重试，直接让下一个候选模型顶上
                    rate_limited = True
                    logger.warning(
                        "model_rate_limited model=%s policy=%s",
                        target.model_name,
                        limiter.policy,
                    )
                    break
                total_attempt += 1
                ran_any_attempt = True
                started = time.perf_counter()
                usage = Usage(input_tokens=0, output_tokens=0)
                try:
                    content, usage = await operation(adapter, target, effective_config)
                except Exception as exc:
                    last_exc = exc
                    self._trace(
                        request_id,
                        request,
                        attempt=total_attempt,
                        status="failed",
                        actual_model=target.model_name,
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
                    actual_model=target.model_name,
                    usage=usage,
                    started=started,
                )
                return target.model_name, content, usage

        if last_exc is not None:
            # 已产生真实调用失败时保留原始异常，避免被误报为限流
            raise to_gateway_error(last_exc) or last_exc
        # 限流是临时状态，优先级高于「不支持」，便于调用方决定是否重试
        if rate_limited:
            self._record_rate_limited(request_id, request)
            raise GatewayError("RATE_LIMITED", "所有候选模型均已触发限流，请稍后重试", 429)
        if not ran_any_attempt and unsupported_skipped:
            self._trace(
                request_id, request, attempt=0, status="failed", error_code="OPERATION_NOT_SUPPORTED"
            )
            raise GatewayError(
                "OPERATION_NOT_SUPPORTED", "候选模型均不支持该调用方式", 501
            )
        self._record_rate_limited(request_id, request)
        raise GatewayError("RATE_LIMITED", "所有候选模型均已触发限流，请稍后重试", 429)

    # ------------------------------------------------------------------ #
    # 流式编排（Chat / Responses 共用候选循环与韧性治理）
    # ------------------------------------------------------------------ #
    async def _run_stream(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        operation: _StreamOp,
        supports: Callable[[Provider], bool],
    ) -> AsyncIterator[str]:
        candidates = [
            ModelTarget.from_setting(setting)
            for setting in self._resolve_candidates(request.model)
        ]
        request_id = uuid.uuid4().hex
        if not candidates:
            self._trace(
                request_id, request, attempt=0, status="failed", error_code="MODEL_NOT_CONFIGURED"
            )
            raise GatewayError("MODEL_NOT_CONFIGURED", "未配置主模型，无法完成调用")

        yielded_any = False
        total_attempt = 0
        last_exc: Exception | None = None
        ran_any_attempt = False
        unsupported_skipped = False
        rate_limited = False

        for target in candidates:
            try:
                adapter = self._get_adapter(target)
            except GatewayError as exc:
                # 单个候选的适配器不可用不应中断整条候选链，记录后继续尝试下一个
                last_exc = exc
                self._trace(
                    request_id,
                    request,
                    attempt=0,
                    status="failed",
                    actual_model=target.model_name,
                    error_code=exc.code,
                )
                continue
            if not supports(adapter):
                unsupported_skipped = True
                continue
            effective_config = ModelConfig.from_extra_params(target.extra_params, model_config)
            for model_attempt in range(1, MAX_ATTEMPTS_PER_MODEL + 1):
                limiter = self._get_limiter(target)
                if not limiter.try_acquire():
                    rate_limited = True
                    logger.warning(
                        "model_rate_limited model=%s policy=%s",
                        target.model_name,
                        limiter.policy,
                    )
                    break
                total_attempt += 1
                ran_any_attempt = True
                started = time.perf_counter()
                sink = StreamSink()
                first_token_ms: int | None = None
                try:
                    async for piece in operation(adapter, target, effective_config, sink):
                        if first_token_ms is None:
                            first_token_ms = int((time.perf_counter() - started) * 1000)
                        yield piece
                        yielded_any = True
                except Exception as exc:
                    last_exc = exc
                    self._trace(
                        request_id,
                        request,
                        attempt=total_attempt,
                        status="failed",
                        actual_model=target.model_name,
                        usage=sink.usage,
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
                    limiter.release(sink.usage.input_tokens + sink.usage.output_tokens)
                if not yielded_any:
                    # 流正常结束却没有任何增量内容，视为上游响应结构异常
                    self._trace(
                        request_id,
                        request,
                        attempt=total_attempt,
                        status="failed",
                        actual_model=target.model_name,
                        usage=sink.usage,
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
                    actual_model=target.model_name,
                    usage=sink.usage,
                    started=started,
                    first_token_ms=first_token_ms,
                )
                return

        if last_exc is not None:
            raise to_gateway_error(last_exc) or last_exc
        # 限流是临时状态，优先级高于「不支持」，便于调用方决定是否重试
        if rate_limited:
            self._record_rate_limited(request_id, request)
            raise GatewayError("RATE_LIMITED", "所有候选模型均已触发限流，请稍后重试", 429)
        if not ran_any_attempt and unsupported_skipped:
            self._trace(
                request_id, request, attempt=0, status="failed", error_code="OPERATION_NOT_SUPPORTED"
            )
            raise GatewayError(
                "OPERATION_NOT_SUPPORTED", "候选模型均不支持该调用方式", 501
            )
        self._record_rate_limited(request_id, request)
        raise GatewayError("RATE_LIMITED", "所有候选模型均已触发限流，请稍后重试", 429)

    # ------------------------------------------------------------------ #
    # 对外统一入口（与路由层解耦：只依赖 LLMRequest，不感知具体适配器）
    # ------------------------------------------------------------------ #
    async def complete(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, str, Usage]:
        async def operation(
            adapter: Provider, target: ModelTarget, config: ModelConfig
        ):
            return await adapter.complete(
                request, target, config, timeout_seconds, response_schema
            )

        return await self._run_non_stream(
            request, model_config, operation, supports=lambda _: True
        )

    async def complete_responses(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> tuple[str, str, Usage]:
        async def operation(
            adapter: Provider, target: ModelTarget, config: ModelConfig
        ):
            return await adapter.complete_responses(  # type: ignore[attr-defined]
                request, target, config, timeout_seconds, response_schema
            )

        return await self._run_non_stream(
            request,
            model_config,
            operation,
            supports=lambda a: isinstance(a, ResponsesCapable),
        )

    def stream(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> AsyncIterator[str]:
        def operation(
            adapter: Provider,
            target: ModelTarget,
            config: ModelConfig,
            sink: StreamSink,
        ):
            return adapter.stream(
                request, target, config, timeout_seconds, response_schema, sink
            )

        return self._run_stream(
            request, model_config, operation, supports=lambda _: True
        )

    def stream_responses(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        response_schema: dict[str, Any] | None,
    ) -> AsyncIterator[str]:
        def operation(
            adapter: Provider,
            target: ModelTarget,
            config: ModelConfig,
            sink: StreamSink,
        ):
            return adapter.stream_responses(  # type: ignore[attr-defined]
                request, target, config, timeout_seconds, response_schema, sink
            )

        return self._run_stream(
            request,
            model_config,
            operation,
            supports=lambda a: isinstance(a, ResponsesCapable),
        )
