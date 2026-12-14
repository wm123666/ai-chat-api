"""LLM 网关编排层。

把与具体供应商协议无关的横切逻辑收敛到一处：

    request.model -> 候选链路解析 -> 按 provider 选适配器 -> 按模型配置选协议
                  -> 按模型限流 -> 指数退避重试 + 主备切换 -> 审计落库

适配器（`Provider`）只做单次传输，编排对所有适配器一视同仁，
因此接入新供应商只需实现传输协议并在注册表登记，无需改动本文件。
OpenAI 的 Chat Completions / Responses 两种协议差异也收敛在本层：
路由层只调用 `complete` / `stream`，协议由候选模型的 `extra_params.protocol` 决定。
"""
from __future__ import annotations

import logging
import time
import uuid
from typing import AsyncIterator, Awaitable, Callable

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
from ..models.request import LLMRequest, StructuredOutput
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
# 候选适配器能力判定：(adapter, 该候选生效的能力/协议配置) -> 是否可用
_Supports = Callable[[Provider, ModelConfig], bool]

# 非正常 finish_reason -> (错误码, 对调用方的说明, HTTP 状态)。
# stop / None 代表上游正常结束；其余结束原因都意味着内容不完整或不可用。
_FINISH_REASON_ERRORS: dict[str, tuple[str, str, int]] = {
    "length": ("OUTPUT_TRUNCATED", "输出达到长度上限被截断（finish_reason=length）", 502),
    "content_filter": (
        "CONTENT_FILTERED",
        "输出被上游安全策略拦截（finish_reason=content_filter）",
        422,
    ),
    "failed": ("UPSTREAM_STREAM_FAILED", "上游流式响应以失败状态结束", 502),
    "tool_calls": (
        "UNSUPPORTED_FINISH_REASON",
        "上游返回工具调用，当前接口不支持（finish_reason=tool_calls）",
        502,
    ),
    "function_call": (
        "UNSUPPORTED_FINISH_REASON",
        "上游返回函数调用，当前接口不支持（finish_reason=function_call）",
        502,
    ),
}


def _finish_reason_error(finish_reason: str | None) -> GatewayError | None:
    """按上游结束原因判定终态：None/stop 视为成功，其余归一化为终态错误。"""
    if finish_reason is None or finish_reason == "stop":
        return None
    if finish_reason in _FINISH_REASON_ERRORS:
        code, message, status_code = _FINISH_REASON_ERRORS[finish_reason]
        return GatewayError(code, message, status_code, finish_reason=finish_reason)
    # 未识别的结束原因：无法确认内容完整，按未完整结束处理
    return GatewayError(
        "INCOMPLETE_STREAM",
        f"上游流式响应未正常结束（finish_reason={finish_reason}）",
        502,
        finish_reason=finish_reason,
    )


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
        """严格路由：按模型组名 model_group 匹配，无匹配返回空列表交由编排层报错。"""
        return _config.get_settings().resolve_candidates(requested_model)

    @staticmethod
    def _default_get_adapter(target: ModelTarget) -> Provider:
        """按候选模型声明的 provider 选择传输适配器，屏蔽厂商协议差异。"""
        return get_provider(target.provider)

    @staticmethod
    def _supports_protocol(adapter: Provider, model_config: ModelConfig) -> bool:
        """Chat Completions 所有适配器均可承载；Responses 需要适配器实现该协议。"""
        return model_config.protocol == "chat" or isinstance(adapter, ResponsesCapable)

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
            usage=usage or Usage(),
            latency_ms=0 if started is None else int((time.perf_counter() - started) * 1000),
            first_token_ms=first_token_ms,
            attempts=attempt,
            status=status,  # type: ignore[arg-type]
            error_code=error_code,
        )

    def _record_rate_limited(self, request_id: str, request: LLMRequest) -> None:
        self._trace(request_id, request, attempt=0, status="failed", error_code="RATE_LIMITED")

    def _resolve_targets(self, request: LLMRequest, request_id: str) -> list[ModelTarget]:
        """解析候选链路；模型组不存在时在发起调用前直接拒绝。"""
        candidates = [
            ModelTarget.from_setting(setting)
            for setting in self._resolve_candidates(request.model)
        ]
        if not candidates:
            self._trace(
                request_id, request, attempt=0, status="failed", error_code="MODEL_NOT_FOUND"
            )
            raise GatewayError(
                "MODEL_NOT_FOUND",
                f"模型组 {request.model} 不存在，请检查 model 参数",
                status_code=404,
            )
        return candidates

    # ------------------------------------------------------------------ #
    # 非流式编排（Chat / Responses 共用）
    # ------------------------------------------------------------------ #
    async def _run_non_stream(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        operation: _NonStreamOp,
        supports: _Supports,
        request_id: str,
        candidates: list[ModelTarget] | None = None,
    ) -> tuple[str, str, Usage]:
        if candidates is None:
            candidates = self._resolve_targets(request, request_id)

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
            effective_config = ModelConfig.from_extra_params(target.extra_params, model_config)
            if not supports(adapter, effective_config):
                # 当前候选模型的适配器不支持其声明的协议，交由候选链上其它模型兜底
                unsupported_skipped = True
                continue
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
                usage = Usage()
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
                    # 成功或失败都归还并发名额，并按实际消耗登记 TPM（未知用量按 0 计）
                    limiter.release(usage.total_tokens)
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
        candidates: list[ModelTarget],
        model_config: ModelConfig,
        operation: _StreamOp,
        supports: _Supports,
        request_id: str,
    ) -> AsyncIterator[str]:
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
            effective_config = ModelConfig.from_extra_params(target.extra_params, model_config)
            if not supports(adapter, effective_config):
                # 当前候选模型的适配器不支持其声明的协议，交由候选链上其它模型兜底
                unsupported_skipped = True
                continue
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
                    # 流结束时（含客户端提前断开）归还并发，按已收集用量登记 TPM（未知按 0）
                    limiter.release(sink.usage.total_tokens)
                finish_error = _finish_reason_error(sink.finish_reason)
                if finish_error is not None:
                    # 上游事件已正常发完，但结束原因表明内容不完整/不可用，
                    # 不能当作成功：记录失败审计并按对应终态错误返回
                    self._trace(
                        request_id,
                        request,
                        attempt=total_attempt,
                        status="failed",
                        actual_model=target.model_name,
                        usage=sink.usage,
                        started=started,
                        error_code=finish_error.code,
                        first_token_ms=first_token_ms,
                    )
                    raise finish_error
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
    # 对外统一入口（与路由层解耦：只依赖 LLMRequest，不感知具体适配器与协议）
    # ------------------------------------------------------------------ #
    async def complete(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        output: StructuredOutput | None,
        *,
        request_id: str | None = None,
        candidates: list[ModelTarget] | None = None,
    ) -> tuple[str, str, Usage]:
        """非流式调用；`request_id` 由 HTTP 入口传入，确保响应与审计账本同源。

        `candidates` 允许入口层传入已预检过的候选链（如 Token 配额过滤后的结果），
        为 None 时由网关按请求 `model` 自行解析。
        """
        request_id = request_id or uuid.uuid4().hex

        async def operation(
            adapter: Provider, target: ModelTarget, config: ModelConfig
        ):
            # 协议差异收敛在此：同一入口按候选的 protocol 选择 Chat / Responses 传输
            if config.protocol == "responses":
                return await adapter.complete_responses(  # type: ignore[attr-defined]
                    request, target, config, timeout_seconds, output
                )
            return await adapter.complete(
                request, target, config, timeout_seconds, output
            )

        return await self._run_non_stream(
            request,
            model_config,
            operation,
            supports=self._supports_protocol,
            request_id=request_id,
            candidates=candidates,
        )

    def stream(
        self,
        request: LLMRequest,
        model_config: ModelConfig,
        timeout_seconds: float,
        output: StructuredOutput | None,
        *,
        request_id: str | None = None,
        candidates: list[ModelTarget] | None = None,
    ) -> AsyncIterator[str]:
        """流式调用；`request_id` 由 HTTP 入口传入，保证 SSE、审计与查询可关联。

        `candidates` 语义同 `complete`：传入预检后的候选链时不再自行解析。
        """
        request_id = request_id or uuid.uuid4().hex

        def operation(
            adapter: Provider,
            target: ModelTarget,
            config: ModelConfig,
            sink: StreamSink,
        ):
            if config.protocol == "responses":
                return adapter.stream_responses(  # type: ignore[attr-defined]
                    request, target, config, timeout_seconds, output, sink
                )
            return adapter.stream(
                request, target, config, timeout_seconds, output, sink
            )

        # 先同步解析候选链路：未知模型在开始推流前就能返回 404，
        # 避免流已建立后只能通过 SSE 错误帧告知客户端
        if candidates is None:
            candidates = self._resolve_targets(request, request_id)
        return self._run_stream(
            request,
            candidates,
            model_config,
            operation,
            supports=self._supports_protocol,
            request_id=request_id,
        )
