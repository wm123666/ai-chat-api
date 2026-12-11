import asyncio
from types import SimpleNamespace

import pytest
from openai import AsyncAzureOpenAI

from app.core.errors import GatewayError
from app.models.model_config import ModelConfig
from app.models.model_target import ModelTarget
from app.models.request import LLMRequest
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
                {"type": "object"},
            )
        )

    assert exc_info.value.code == "STRUCTURED_OUTPUT_UNSUPPORTED"


def test_model_config_from_extra_params_overrides_defaults():
    default = ModelConfig(supports_structured_output=True)

    config = ModelConfig.from_extra_params(
        {"supports_structured_output": "false", "structured_output_mode": "json_object"},
        default,
    )
    assert config.supports_structured_output is False
    assert config.structured_output_mode == "json_object"

    fallback = ModelConfig.from_extra_params({"structured_output_mode": "bogus"}, default)
    assert fallback.supports_structured_output is True
    assert fallback.structured_output_mode == "json_schema"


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
                ModelConfig(
                    supports_structured_output=True,
                    structured_output_mode="json_object",
                ),
                5,
                {"type": "object"},
                sink,
            )
        ]

    assert asyncio.run(collect()) == []
    assert seen["stream"] is True
    assert seen["response_format"] == {"type": "json_object"}
    assert seen["timeout"] == 5
    assert seen["messages"][0]["role"] == "system"
