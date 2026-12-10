import asyncio
import uuid
from types import SimpleNamespace


def _setting():
    return SimpleNamespace(
        id=f"resp-{uuid.uuid4().hex[:8]}",
        model_name="gpt-4o-mini",
        api_key="k",
        base_url=None,
        extra_params={},
    )


def _provider(create):
    from app.providers.openai_compatible import OpenAICompatibleProvider

    provider = OpenAICompatibleProvider()
    provider._get_candidates = lambda: [_setting()]
    provider._resolve_candidates = lambda requested_model: [_setting()]
    provider._build_client = lambda setting: (
        SimpleNamespace(responses=SimpleNamespace(create=create)),
        setting.model_name,
    )
    return provider


def test_complete_responses_extracts_text_and_usage(client):
    from app.models.request import LLMRequest
    from app.models.model_config import ModelConfig
    from app.services import trace_service

    async def create(**kwargs):
        # 请求体应使用 Responses API 的 input 字段
        assert kwargs["model"] == "gpt-4o-mini"
        assert kwargs["input"] == [{"role": "user", "content": "hi"}]
        return SimpleNamespace(
            output_text="hello",
            usage=SimpleNamespace(input_tokens=4, output_tokens=2),
        )

    provider = _provider(create)
    trace_service.CALL_TRACES.clear()
    model_name, content, usage = asyncio.run(
        provider.complete_responses(
            LLMRequest(model="deepseek", messages=[{"role": "user", "content": "hi"}]),
            ModelConfig(supports_structured_output=True),
            5,
            None,
        )
    )

    assert (model_name, content) == ("gpt-4o-mini", "hello")
    assert (usage.input_tokens, usage.output_tokens) == (4, 2)
    trace = trace_service.CALL_TRACES[-1]
    assert trace.status == "success"
    assert trace.output_tokens == 2


def test_complete_responses_falls_back_to_output_items(client):
    """SDK 未提供 output_text 属性时，应能解析 output 结构。"""
    from app.models.request import LLMRequest
    from app.models.model_config import ModelConfig

    async def create(**kwargs):
        return SimpleNamespace(
            output_text=None,
            output=[
                SimpleNamespace(
                    content=[SimpleNamespace(type="output_text", text="部分A")]
                ),
                SimpleNamespace(
                    content=[SimpleNamespace(type="output_text", text="部分B")]
                ),
            ],
            usage=None,
        )

    provider = _provider(create)
    _, content, usage = asyncio.run(
        provider.complete_responses(
            LLMRequest(model="deepseek", messages=[{"role": "user", "content": "hi"}]),
            ModelConfig(supports_structured_output=True),
            5,
            None,
        )
    )

    assert content == "部分A部分B"
    assert (usage.input_tokens, usage.output_tokens) == (0, 0)


def test_stream_responses_yields_deltas_and_records_usage(client):
    from app.models.request import LLMRequest
    from app.models.model_config import ModelConfig
    from app.services import trace_service

    class FakeEventStream:
        def __aiter__(self):
            async def generator():
                yield SimpleNamespace(type="response.output_text.delta", delta="he")
                yield SimpleNamespace(type="response.output_text.delta", delta="llo")
                yield SimpleNamespace(
                    type="response.completed",
                    response=SimpleNamespace(
                        usage=SimpleNamespace(input_tokens=5, output_tokens=3)
                    ),
                )

            return generator()

    async def create(**kwargs):
        assert kwargs["stream"] is True
        return FakeEventStream()

    provider = _provider(create)
    trace_service.CALL_TRACES.clear()

    async def collect():
        chunks = []
        async for piece in provider.stream_responses(
            LLMRequest(model="deepseek", messages=[{"role": "user", "content": "hi"}]),
            ModelConfig(supports_structured_output=True),
            5,
            None,
        ):
            chunks.append(piece)
        return chunks

    chunks = asyncio.run(collect())

    assert chunks == ["he", "llo"]
    trace = trace_service.CALL_TRACES[-1]
    assert trace.status == "success"
    assert (trace.input_tokens, trace.output_tokens) == (5, 3)
    assert trace.first_token_ms is not None
