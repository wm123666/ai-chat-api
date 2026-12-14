import asyncio
from types import SimpleNamespace

import pytest
from openai import AsyncAzureOpenAI

from app.core.errors import GatewayError
from app.models.model_config import ModelConfig
from app.models.model_target import ModelTarget
from app.models.request import LLMRequest, StructuredOutput
from app.providers import get_provider
from app.providers.azure_openai import AzureOpenAIProvider
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.providers.protocol import StreamSink


def _target(**overrides) -> ModelTarget:
    data = {
        "id": "target-1",
        "model_name": "mock-model",
        "provider": "openai",
        "api_key": "k",
        "base_url": None,
        "extra_params": {},
    }
    data.update(overrides)
    return ModelTarget(**data)


def _request() -> LLMRequest:
    return LLMRequest(model="prod-chat", messages=[{"role": "user", "content": "hi"}])


def test_azure_provider_is_registered():
    assert isinstance(get_provider("azure-openai"), AzureOpenAIProvider)
    assert isinstance(get_provider("Azure-OpenAI"), AzureOpenAIProvider)


def test_azure_provider_requires_endpoint_and_api_version():
    provider = AzureOpenAIProvider()
    with pytest.raises(GatewayError) as exc_info:
        provider._create_client(_target(provider="azure-openai"))

    assert exc_info.value.code == "PROVIDER_NOT_CONFIGURED"


def test_azure_provider_builds_azure_client():
    client = AzureOpenAIProvider()._create_client(
        _target(
            provider="azure-openai",
            base_url="https://example.openai.azure.com",
            extra_params={"api_version": "2024-02-01"},
        )
    )

    assert isinstance(client, AsyncAzureOpenAI)


def test_client_is_reused_for_same_credentials(monkeypatch):
    provider = OpenAICompatibleProvider()
    created: list[ModelTarget] = []

    def fake_create(target: ModelTarget):
        created.append(target)
        return SimpleNamespace(name=f"client-{len(created)}")

    monkeypatch.setattr(provider, "_create_client", fake_create)

    first, _ = provider._build_client(_target())
    second, _ = provider._build_client(_target())
    assert first is second
    assert len(created) == 1

    # 鉴权参数变化时应重建客户端，避免串用旧密钥
    third, _ = provider._build_client(_target(api_key="k2"))
    assert third is not second
    assert len(created) == 2


def test_structured_output_unsupported_raises():
    provider = OpenAICompatibleProvider()

    async def create(**kwargs):
        raise AssertionError("能力校验应在发起上游调用前完成")

    provider._build_client = lambda target: (
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
        target.model_name,
    )

    with pytest.raises(GatewayError) as exc_info:
        asyncio.run(
            provider.complete(
                _request(),
                _target(),
                ModelConfig(supports_structured_output=False),
                5,
                StructuredOutput(mode="json_schema", schema={"type": "object"}),
            )
        )

    assert exc_info.value.code == "STRUCTURED_OUTPUT_UNSUPPORTED"


def test_model_config_from_extra_params_overrides_defaults():
    default = ModelConfig(supports_structured_output=True)

    config = ModelConfig.from_extra_params({"supports_structured_output": "false"}, default)
    assert config.supports_structured_output is False

    # 协议默认走 Chat Completions，可由 extra_params 覆盖为 Responses
    assert config.protocol == "chat"
    responses = ModelConfig.from_extra_params({"protocol": "responses"}, default)
    assert responses.protocol == "responses"
    assert ModelConfig.from_extra_params({"protocol": "bogus"}, default).protocol == "chat"


def test_stream_uses_unified_request_builder():
    """流式请求应复用非流式的请求体构建，保证结构化输出等字段不丢失。"""
    seen: dict = {}

    class FakeCompletions:
        async def create(self, **kwargs):
            seen.update(kwargs)

            async def generator():
                yield SimpleNamespace(choices=[], usage=None)

            return generator()

    provider = OpenAICompatibleProvider()
    provider._build_client = lambda target: (
        SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions())),
        target.model_name,
    )
    sink = StreamSink()

    async def collect():
        return [
            piece
            async for piece in provider.stream(
                _request(),
                _target(),
                ModelConfig(supports_structured_output=True),
                5,
                StructuredOutput(mode="json_schema", schema={"type": "object"}),
                sink,
            )
        ]

    assert asyncio.run(collect()) == []
    assert seen["stream"] is True
    assert seen["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "agent_response", "strict": True, "schema": {"type": "object"}},
    }
    assert seen["timeout"] == 5
    assert seen["messages"] == [{"role": "user", "content": "hi"}]


def test_stream_records_finish_reason():
    """流式块中的 finish_reason 应写入 sink，供网关判定终态。"""

    class FakeCompletions:
        async def create(self, **kwargs):
            async def generator():
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content="你"), finish_reason=None
                        )
                    ],
                    usage=None,
                )
                yield SimpleNamespace(
                    choices=[
                        SimpleNamespace(
                            delta=SimpleNamespace(content=None), finish_reason="length"
                        )
                    ],
                    usage=None,
                )

            return generator()

    provider = OpenAICompatibleProvider()
    provider._build_client = lambda target: (
        SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions())),
        target.model_name,
    )
    sink = StreamSink()

    async def collect():
        return [
            piece
            async for piece in provider.stream(
                _request(),
                _target(),
                ModelConfig(supports_structured_output=True),
                5,
                None,
                sink,
            )
        ]

    assert asyncio.run(collect()) == ["你"]
    assert sink.finish_reason == "length"


def _recording_provider(response):
    """构造一个记录上游请求体的 provider，避免触网。"""
    seen: dict = {}

    class FakeCompletions:
        async def create(self, **kwargs):
            seen.update(kwargs)
            return response

    provider = OpenAICompatibleProvider()
    provider._build_client = lambda target: (
        SimpleNamespace(chat=SimpleNamespace(completions=FakeCompletions())),
        target.model_name,
    )
    return provider, seen


def test_response_format_json_schema_uses_client_name_and_strict():
    provider, seen = _recording_provider(
        SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"ok": true}'))],
            usage=None,
        )
    )
    output = StructuredOutput(
        mode="json_schema",
        schema={"type": "object"},
        name="answer",
        strict=False,
    )

    asyncio.run(
        provider.complete(
            _request(), _target(), ModelConfig(supports_structured_output=True), 5, output
        )
    )

    assert seen["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "answer", "strict": False, "schema": {"type": "object"}},
    }


def test_response_format_json_object_without_schema_skips_validation():
    """显式 json_object 且未给 Schema 时，只约束 JSON 形态，不注入提示词也不校验内容。"""
    provider, seen = _recording_provider(
        SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="not-json"))],
            usage=None,
        )
    )

    content, _ = asyncio.run(
        provider.complete(
            _request(),
            _target(),
            ModelConfig(supports_structured_output=True),
            5,
            StructuredOutput(mode="json_object"),
        )
    )

    assert content == "not-json"
    assert seen["response_format"] == {"type": "json_object"}
    assert all(message["role"] != "system" for message in seen["messages"])
