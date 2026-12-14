import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.core.errors import GatewayError
from app.models.model_config import ModelConfig
from app.models.request import LLMRequest, StructuredOutput
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.providers.protocol import StreamSink


def _setting():
    return SimpleNamespace(
        id=f"resp-{uuid.uuid4().hex[:8]}",
        model_name="gpt-4o-mini",
        api_key="k",
        base_url=None,
        extra_params={},
    )


def _provider(create):
    provider = OpenAICompatibleProvider()
    provider._build_client = lambda setting: (
        SimpleNamespace(responses=SimpleNamespace(create=create)),
        setting.model_name,
    )
    return provider


def _request():
    return LLMRequest(model="deepseek", messages=[{"role": "user", "content": "hi"}])


def test_complete_responses_extracts_text_and_usage(client):
    async def create(**kwargs):
        # 请求体应使用 Responses API 的 input 字段
        assert kwargs["model"] == "gpt-4o-mini"
        assert kwargs["input"] == [{"role": "user", "content": "hi"}]
        return SimpleNamespace(
            output_text="hello",
            usage=SimpleNamespace(input_tokens=4, output_tokens=2),
        )

    content, usage = asyncio.run(
        _provider(create).complete_responses(
            _request(), _setting(), ModelConfig(supports_structured_output=True), 5, None
        )
    )

    assert content == "hello"
    assert (usage.input_tokens, usage.output_tokens) == (4, 2)


def test_complete_responses_falls_back_to_output_items(client):
    """SDK 未提供 output_text 属性时，应能解析 output 结构。"""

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

    content, usage = asyncio.run(
        _provider(create).complete_responses(
            _request(), _setting(), ModelConfig(supports_structured_output=True), 5, None
        )
    )

    assert content == "部分A部分B"
    # 上游未返回 usage 时保留未知（None），不能误记为 0
    assert (usage.input_tokens, usage.output_tokens) == (None, None)
    assert usage.is_known is False


def test_stream_responses_yields_deltas_and_writes_usage_to_sink(client):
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

    sink = StreamSink()

    async def collect():
        return [
            piece
            async for piece in _provider(create).stream_responses(
                _request(),
                _setting(),
                ModelConfig(supports_structured_output=True),
                5,
                None,
                sink,
            )
        ]

    chunks = asyncio.run(collect())

    assert chunks == ["he", "llo"]
    assert (sink.usage.input_tokens, sink.usage.output_tokens) == (5, 3)


def test_complete_responses_maps_structured_output_to_text_format(client):
    seen: dict = {}

    async def create(**kwargs):
        seen.update(kwargs)
        return SimpleNamespace(
            output_text='{"ok": true}',
            usage=SimpleNamespace(input_tokens=1, output_tokens=1),
        )

    output = StructuredOutput(
        mode="json_schema", schema={"type": "object"}, name="answer", strict=True
    )

    content, _ = asyncio.run(
        _provider(create).complete_responses(
            _request(), _setting(), ModelConfig(supports_structured_output=True), 5, output
        )
    )

    assert content == '{"ok": true}'
    assert seen["text"] == {
        "format": {
            "type": "json_schema",
            "name": "answer",
            "strict": True,
            "schema": {"type": "object"},
        }
    }


def _collect_stream_responses(create) -> tuple[list[str], StreamSink]:
    sink = StreamSink()

    async def collect():
        return [
            piece
            async for piece in _provider(create).stream_responses(
                _request(),
                _setting(),
                ModelConfig(supports_structured_output=True),
                5,
                None,
                sink,
            )
        ]

    return asyncio.run(collect()), sink


def test_stream_responses_incomplete_maps_max_output_tokens_to_length():
    """response.incomplete 应映射为 length，交由网关判定为截断终态。"""

    class FakeEventStream:
        def __aiter__(self):
            async def generator():
                yield SimpleNamespace(type="response.output_text.delta", delta="半")
                yield SimpleNamespace(
                    type="response.incomplete",
                    response=SimpleNamespace(
                        usage=SimpleNamespace(input_tokens=5, output_tokens=3),
                        incomplete_details=SimpleNamespace(reason="max_output_tokens"),
                    ),
                )

            return generator()

    async def create(**kwargs):
        return FakeEventStream()

    chunks, sink = _collect_stream_responses(create)

    assert chunks == ["半"]
    assert sink.finish_reason == "length"
    assert (sink.usage.input_tokens, sink.usage.output_tokens) == (5, 3)


def test_stream_responses_completed_records_stop():
    class FakeEventStream:
        def __aiter__(self):
            async def generator():
                yield SimpleNamespace(type="response.output_text.delta", delta="ok")
                yield SimpleNamespace(
                    type="response.completed",
                    response=SimpleNamespace(usage=None),
                )

            return generator()

    async def create(**kwargs):
        return FakeEventStream()

    _, sink = _collect_stream_responses(create)

    assert sink.finish_reason == "stop"


def test_stream_responses_missing_terminal_event_is_invalid():
    """缺少终态事件说明流被中断，仍按无效响应处理。"""

    class FakeEventStream:
        def __aiter__(self):
            async def generator():
                yield SimpleNamespace(type="response.output_text.delta", delta="半")

            return generator()

    async def create(**kwargs):
        return FakeEventStream()

    with pytest.raises(GatewayError) as exc_info:
        _collect_stream_responses(create)

    assert exc_info.value.code == "INVALID_UPSTREAM_RESPONSE"
