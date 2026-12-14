import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.core.errors import GatewayError
from app.models.model_config import ModelConfig
from app.models.request import LLMRequest
from app.models.usage import Usage
from app.providers import get_provider, is_provider_registered, register_provider
from app.providers.gateway import LLMGateway
from app.providers.openai_compatible import OpenAICompatibleProvider


def _setting(model_name: str, provider: str, **extra_params) -> SimpleNamespace:
    return SimpleNamespace(
        id=f"{model_name}-{uuid.uuid4().hex[:8]}",
        model_name=model_name,
        provider=provider,
        api_key="k",
        base_url=None,
        extra_params=extra_params,
    )


class _ChatAdapter:
    """只实现 Chat 能力的假适配器，用于验证 Responses 候选过滤。"""

    def __init__(self, content: str):
        self.content = content
        self.calls: list[str] = []

    async def complete(
        self, request, target, model_config, timeout_seconds, output
    ):
        self.calls.append(target.model_name)
        return self.content, Usage(input_tokens=1, output_tokens=1)


class _ResponsesAdapter(_ChatAdapter):
    """同时实现 Responses 能力的假适配器。"""

    def __init__(self, content: str):
        super().__init__(content)
        self.protocols: list[str] = []

    async def complete_responses(
        self, request, target, model_config, timeout_seconds, output
    ):
        self.protocols.append("responses")
        self.calls.append(target.model_name)
        return self.content, Usage(input_tokens=1, output_tokens=1)

    async def stream_responses(
        self, request, target, model_config, timeout_seconds, output, sink
    ):
        self.protocols.append("responses-stream")
        self.calls.append(target.model_name)
        yield self.content


def _request() -> LLMRequest:
    return LLMRequest(model="prod-chat", messages=[{"role": "user", "content": "hi"}])


def test_gateway_selects_adapter_by_provider(client):
    """主候选被限流后，应切换到备用候选自己的 provider 适配器。"""
    provider_a = f"test-provider-a-{uuid.uuid4().hex[:8]}"
    provider_b = f"test-provider-b-{uuid.uuid4().hex[:8]}"
    adapter_a = _ChatAdapter("from-a")
    adapter_b = _ChatAdapter("from-b")
    register_provider(provider_a, adapter_a)
    register_provider(provider_b, adapter_b)

    primary = _setting("model-a", provider_a, max_concurrency=1)
    backup = _setting("model-b", provider_b)

    gateway = LLMGateway()
    gateway._resolve_candidates = lambda requested_model: [primary, backup]

    # 占满主模型并发，强制网关走备用模型及其适配器
    limiter = gateway._get_limiter(primary)
    assert limiter.try_acquire() is True
    try:
        model_name, content, _ = asyncio.run(
            gateway.complete(
                _request(), ModelConfig(supports_structured_output=True), 5, None
            )
        )
    finally:
        limiter.release()

    assert (model_name, content) == ("model-b", "from-b")
    assert adapter_a.calls == []
    assert adapter_b.calls == ["model-b"]
    # 注册表匹配忽略大小写与首尾空格
    assert get_provider(f"  {provider_a.upper()}  ") is adapter_a


def test_registry_normalizes_and_rejects_unknown():
    assert is_provider_registered(" OpenAI ")
    assert isinstance(get_provider("DeepSeek"), OpenAICompatibleProvider)
    with pytest.raises(GatewayError) as exc_info:
        get_provider("not-registered-xyz")
    assert exc_info.value.code == "PROVIDER_NOT_SUPPORTED"


def test_gateway_dispatches_protocol_from_model_config(client):
    """同一入口按候选 extra_params.protocol 选择 Chat 或 Responses 传输。"""
    provider = f"protocol-{uuid.uuid4().hex[:8]}"
    adapter = _ResponsesAdapter("resp-content")
    register_provider(provider, adapter)

    responses_setting = _setting("model-responses", provider, protocol="responses")
    chat_setting = _setting("model-chat", provider)

    gateway = LLMGateway()
    config = ModelConfig(supports_structured_output=True)

    gateway._resolve_candidates = lambda requested_model: [responses_setting]
    asyncio.run(gateway.complete(_request(), config, 5, None))
    assert adapter.protocols == ["responses"]

    async def collect():
        return [
            piece
            async for piece in gateway.stream(_request(), config, 5, None)
        ]

    assert asyncio.run(collect()) == ["resp-content"]
    assert adapter.protocols == ["responses", "responses-stream"]

    # 未声明 protocol 时仍走 Chat Completions，保持原有默认行为
    gateway._resolve_candidates = lambda requested_model: [chat_setting]
    asyncio.run(gateway.complete(_request(), config, 5, None))
    assert adapter.protocols == ["responses", "responses-stream"]


def test_rate_limited_takes_precedence_over_unsupported(client):
    """候选同时存在「不支持该调用方式」与「已限流」时，应返回 429。"""
    chat_provider = f"chat-only-{uuid.uuid4().hex[:8]}"
    limited_provider = f"limited-{uuid.uuid4().hex[:8]}"
    register_provider(chat_provider, _ChatAdapter("chat"))
    register_provider(limited_provider, _ResponsesAdapter("limited"))

    # 两个候选都声明 responses 协议：前者适配器不支持该协议被跳过，后者被限流
    unsupported = _setting("model-responses-unsupported", chat_provider, protocol="responses")
    limited = _setting(
        "model-limited", limited_provider, protocol="responses", max_concurrency=1
    )

    gateway = LLMGateway()
    gateway._resolve_candidates = lambda requested_model: [unsupported, limited]

    limiter = gateway._get_limiter(limited)
    assert limiter.try_acquire() is True
    try:
        with pytest.raises(GatewayError) as exc_info:
            asyncio.run(
                gateway.complete(
                    _request(), ModelConfig(supports_structured_output=True), 5, None
                )
            )
    finally:
        limiter.release()

    assert exc_info.value.code == "RATE_LIMITED"
    assert exc_info.value.status_code == 429


def test_unknown_model_returns_model_not_found():
    """严格路由：未知模型返回 404 MODEL_NOT_FOUND，不再回退全局主备。"""
    gateway = LLMGateway()
    gateway._resolve_candidates = lambda requested_model: []

    with pytest.raises(GatewayError) as exc_info:
        asyncio.run(
            gateway.complete(
                _request(), ModelConfig(supports_structured_output=True), 5, None
            )
        )

    assert exc_info.value.code == "MODEL_NOT_FOUND"
    assert exc_info.value.status_code == 404
    assert "模型组" in exc_info.value.message


def test_unknown_model_stream_rejected_before_streaming():
    """流式入口同样在开始推流前拒绝未知模型，避免只能靠 SSE 错误帧告知。"""
    gateway = LLMGateway()
    gateway._resolve_candidates = lambda requested_model: []

    with pytest.raises(GatewayError) as exc_info:
        gateway.stream(_request(), ModelConfig(supports_structured_output=True), 5, None)

    assert exc_info.value.code == "MODEL_NOT_FOUND"
    assert exc_info.value.status_code == 404


def test_finish_reason_mapping():
    from app.providers.gateway import _finish_reason_error

    assert _finish_reason_error(None) is None
    assert _finish_reason_error("stop") is None

    length = _finish_reason_error("length")
    assert (length.code, length.finish_reason) == ("OUTPUT_TRUNCATED", "length")

    filtered = _finish_reason_error("content_filter")
    assert (filtered.code, filtered.finish_reason) == ("CONTENT_FILTERED", "content_filter")

    unknown = _finish_reason_error("mystery")
    assert (unknown.code, unknown.finish_reason) == ("INCOMPLETE_STREAM", "mystery")


class _FinishReasonAdapter:
    """产出内容后写入指定 finish_reason，模拟上游异常结束。"""

    def __init__(self, finish_reason: str):
        self.finish_reason = finish_reason

    async def stream(self, request, target, model_config, timeout_seconds, output, sink):
        yield "部分"
        sink.finish_reason = self.finish_reason


def test_gateway_stream_maps_finish_reason_to_terminal_error():
    provider = f"finish-{uuid.uuid4().hex[:8]}"
    register_provider(provider, _FinishReasonAdapter("length"))
    setting = _setting("model-length", provider)

    gateway = LLMGateway()
    gateway._resolve_candidates = lambda requested_model: [setting]

    async def collect():
        return [
            piece
            async for piece in gateway.stream(
                _request(), ModelConfig(supports_structured_output=True), 5, None
            )
        ]

    with pytest.raises(GatewayError) as exc_info:
        asyncio.run(collect())

    assert exc_info.value.code == "OUTPUT_TRUNCATED"
    assert exc_info.value.finish_reason == "length"
