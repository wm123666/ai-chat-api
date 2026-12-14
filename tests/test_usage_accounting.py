"""Token 分类保留、未知用量口径、请求标识贯通与预处理失败落账的单元测试。

这些用例不依赖 PostgreSQL：审计落库被替换为空实现，
断言只针对进程内 `CALL_TRACES` 与纯函数。
"""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.core.errors import GatewayError
from app.models.model_config import ModelConfig
from app.models.request import LLMRequest
from app.models.usage import Usage
from app.providers import register_provider
from app.providers.gateway import LLMGateway
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.routers.stats import _aggregate
from app.services import trace_service


def _request() -> LLMRequest:
    return LLMRequest(model="prod-chat", messages=[{"role": "user", "content": "hi"}])


def _trace_for(request_id: str):
    return next(
        (item for item in trace_service.CALL_TRACES if item.request_id == request_id),
        None,
    )


# ─── 上游 Token 分类保留 ───


def test_chat_usage_preserves_cached_and_reasoning_categories():
    raw_usage = SimpleNamespace(
        prompt_tokens=10,
        completion_tokens=4,
        prompt_tokens_details=SimpleNamespace(cached_tokens=6),
        completion_tokens_details=SimpleNamespace(reasoning_tokens=3),
    )

    usage = OpenAICompatibleProvider._extract_chat_usage(raw_usage)

    assert usage.input_tokens == 10
    assert usage.output_tokens == 4
    assert usage.cached_tokens == 6
    assert usage.reasoning_tokens == 3
    assert usage.is_known is True


def test_responses_usage_preserves_cached_and_reasoning_categories():
    raw_usage = SimpleNamespace(
        input_tokens=8,
        output_tokens=5,
        input_tokens_details=SimpleNamespace(cached_tokens=2),
        output_tokens_details=SimpleNamespace(reasoning_tokens=4),
    )

    usage = OpenAICompatibleProvider._extract_responses_usage(raw_usage)

    assert usage.input_tokens == 8
    assert usage.output_tokens == 5
    assert usage.cached_tokens == 2
    assert usage.reasoning_tokens == 4


def test_missing_upstream_usage_stays_unknown_instead_of_zero():
    usage = OpenAICompatibleProvider._extract_chat_usage(None)

    assert usage.input_tokens is None
    assert usage.output_tokens is None
    assert usage.cached_tokens is None
    assert usage.reasoning_tokens is None
    assert usage.is_known is False
    # 限流等必须有数值的场景按 0 计入，但账本仍保留 None
    assert usage.total_tokens == 0


def test_parse_completion_without_usage_reports_unknown():
    completion = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content="ok"))],
        usage=None,
    )

    content, usage = OpenAICompatibleProvider._parse_completion(completion, None)

    assert content == "ok"
    assert usage.is_known is False


# ─── 成本核算口径 ───


def test_cost_is_unknown_when_usage_or_model_is_unknown():
    assert trace_service.calculate_cost("gpt-4o", Usage()) is None
    assert trace_service.calculate_cost(None, Usage(input_tokens=1, output_tokens=1)) is None


def test_cost_uses_known_usage():
    cost = trace_service.calculate_cost(
        "gpt-4o", Usage(input_tokens=1_000_000, output_tokens=1_000_000)
    )

    assert cost == pytest.approx(12.5)


# ─── 请求标识贯通与预处理失败 ───


def test_preprocessing_failure_is_recorded_with_shared_request_id(monkeypatch):
    monkeypatch.setattr(trace_service, "_persist_trace", lambda trace: None)

    trace_service.record_preprocessing_failure(
        "req-preprocess", "prod-chat", None, "unknown_prompt_template"
    )

    trace = _trace_for("req-preprocess")
    assert trace is not None
    assert trace.status == "failed"
    assert trace.error_code == "unknown_prompt_template"
    assert trace.actual_model is None
    assert trace.attempts == 0
    assert trace.input_tokens is None
    assert trace.output_tokens is None
    assert trace.cost_usd is None


class _UsageAdapter:
    def __init__(self, usage: Usage):
        self.usage = usage

    async def complete(self, request, target, model_config, timeout_seconds, output):
        return "ok", self.usage


def _run_single_candidate(usage: Usage, request_id: str):
    provider = f"usage-{uuid.uuid4().hex[:8]}"
    register_provider(provider, _UsageAdapter(usage))
    setting = SimpleNamespace(
        id=f"setting-{uuid.uuid4().hex[:8]}",
        model_name="gpt-4o",
        provider=provider,
        api_key="k",
        base_url=None,
        extra_params={},
    )
    gateway = LLMGateway()
    gateway._resolve_candidates = lambda requested_model: [setting]
    return asyncio.run(
        gateway.complete(
            _request(),
            ModelConfig(supports_structured_output=True),
            5,
            None,
            request_id=request_id,
        )
    )


def test_gateway_traces_classified_usage_with_request_id(monkeypatch):
    monkeypatch.setattr(trace_service, "_persist_trace", lambda trace: None)

    _, _, usage = _run_single_candidate(
        Usage(input_tokens=10, output_tokens=4, cached_tokens=6, reasoning_tokens=3),
        request_id="req-classified",
    )

    trace = _trace_for("req-classified")
    assert trace is not None
    assert trace.status == "success"
    assert trace.input_tokens == usage.input_tokens == 10
    assert trace.output_tokens == usage.output_tokens == 4
    assert trace.cached_tokens == 6
    assert trace.reasoning_tokens == 3
    assert trace.cost_usd == pytest.approx((10 * 2.5 + 4 * 10.0) / 1_000_000)


def test_gateway_traces_unknown_usage_as_null(monkeypatch):
    monkeypatch.setattr(trace_service, "_persist_trace", lambda trace: None)

    _run_single_candidate(Usage(), request_id="req-unknown")

    trace = _trace_for("req-unknown")
    assert trace is not None
    assert trace.input_tokens is None
    assert trace.output_tokens is None
    assert trace.cost_usd is None


def test_model_not_found_trace_uses_caller_request_id(monkeypatch):
    monkeypatch.setattr(trace_service, "_persist_trace", lambda trace: None)
    gateway = LLMGateway()
    gateway._resolve_candidates = lambda requested_model: []

    with pytest.raises(GatewayError) as exc_info:
        asyncio.run(
            gateway.complete(
                _request(),
                ModelConfig(supports_structured_output=True),
                5,
                None,
                request_id="req-404",
            )
        )

    assert exc_info.value.code == "MODEL_NOT_FOUND"
    trace = _trace_for("req-404")
    assert trace is not None
    assert trace.error_code == "MODEL_NOT_FOUND"
    assert trace.input_tokens is None


# ─── 统计聚合的未知口径 ───


def _row(**overrides):
    data = {
        "input_tokens": None,
        "output_tokens": None,
        "cached_tokens": None,
        "reasoning_tokens": None,
        "cost_usd": None,
        "latency_ms": 1,
        "first_token_ms": None,
        "error_code": None,
    }
    data.update(overrides)
    return SimpleNamespace(**data)


def test_aggregate_separates_known_and_unknown_usage():
    rows = [
        _row(
            input_tokens=10,
            output_tokens=5,
            cached_tokens=2,
            reasoning_tokens=1,
            cost_usd=0.1,
            latency_ms=3,
        ),
        _row(error_code="UPSTREAM_TIMEOUT"),
    ]

    aggregate = _aggregate(rows)

    assert aggregate["calls"] == 2
    assert aggregate["input_tokens"] == 10
    assert aggregate["output_tokens"] == 5
    assert aggregate["cached_tokens"] == 2
    assert aggregate["reasoning_tokens"] == 1
    assert aggregate["cost_usd"] == 0.1
    assert aggregate["unknown_usage_calls"] == 1
    assert aggregate["unknown_cost_calls"] == 1
    assert aggregate["error_codes"] == {"UPSTREAM_TIMEOUT": 1}


def test_aggregate_returns_unknown_when_all_rows_missing_usage():
    aggregate = _aggregate([_row()])

    assert aggregate["input_tokens"] is None
    assert aggregate["output_tokens"] is None
    assert aggregate["cost_usd"] is None
    assert aggregate["unknown_usage_calls"] == 1


def test_aggregate_empty_window_is_zero():
    aggregate = _aggregate([])

    assert aggregate["calls"] == 0
    assert aggregate["input_tokens"] == 0
    assert aggregate["cost_usd"] == 0
