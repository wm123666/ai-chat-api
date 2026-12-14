import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.core.errors import GatewayError
from app.models.model_config import ModelConfig
from app.models.request import LLMRequest, StructuredOutput
from app.providers.openai_compatible import OpenAICompatibleProvider


def _setting():
    return SimpleNamespace(
        id=f"validation-{uuid.uuid4().hex[:8]}",
        model_name="mock-model",
        api_key="k",
        base_url=None,
        extra_params={},
    )


def _provider(create):
    provider = OpenAICompatibleProvider()
    provider._build_client = lambda setting: (
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
        setting.model_name,
    )
    return provider


def _complete(provider, output=None):
    return asyncio.run(
        provider.complete(
            LLMRequest(model="prod-chat", messages=[{"role": "user", "content": "hi"}]),
            _setting(),
            ModelConfig(supports_structured_output=True),
            5,
            output,
        )
    )


def test_missing_choices_is_invalid_response(client):
    async def create(**kwargs):
        return SimpleNamespace(choices=[], usage=None)

    with pytest.raises(GatewayError) as exc_info:
        _complete(_provider(create))

    assert exc_info.value.code == "INVALID_UPSTREAM_RESPONSE"


def test_missing_content_is_invalid_response(client):
    async def create(**kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=None))], usage=None
        )

    with pytest.raises(GatewayError) as exc_info:
        _complete(_provider(create))

    assert exc_info.value.code == "INVALID_UPSTREAM_RESPONSE"


def test_non_json_output_rejected_when_schema_required(client):
    async def create(**kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content="not-json"))], usage=None
        )

    with pytest.raises(GatewayError) as exc_info:
        _complete(
            _provider(create),
            output=StructuredOutput(mode="json_schema", schema={"type": "object"}),
        )

    assert exc_info.value.code == "INVALID_JSON_OUTPUT"


def test_schema_mismatch_rejected(client):
    async def create(**kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"answer": 1}'))],
            usage=None,
        )

    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    with pytest.raises(GatewayError) as exc_info:
        _complete(
            _provider(create),
            output=StructuredOutput(mode="json_schema", schema=schema),
        )

    assert exc_info.value.code == "SCHEMA_VALIDATION_FAILED"


def test_valid_schema_output_passes(client):
    async def create(**kwargs):
        return SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content='{"answer": "ok"}'))],
            usage=SimpleNamespace(prompt_tokens=2, completion_tokens=1),
        )

    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": False,
    }
    content, usage = _complete(
        _provider(create), output=StructuredOutput(mode="json_schema", schema=schema)
    )

    assert content == '{"answer": "ok"}'
    assert (usage.input_tokens, usage.output_tokens) == (2, 1)
