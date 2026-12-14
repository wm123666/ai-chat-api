import asyncio
import json

from app.core.errors import GatewayError
from app.models.usage import Usage
from app.routers.chat import _sse_stream


class _FakeProvider:
    """替代真实供应商调用，避免测试触网。"""

    async def complete(
        self, request, model_config, timeout_seconds, output, *, request_id=None, candidates=None
    ):
        return "fake-model", "你好", Usage(input_tokens=3, output_tokens=2)


def test_chat_returns_usage_and_latency(client, monkeypatch):
    import app.routers.chat as chat_router

    monkeypatch.setattr(chat_router, "gateway_provider", _FakeProvider())
    response = client.post(
        "/chat/v1/llm",
        json={"model": "deepseek", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["model"] == "fake-model"
    assert body["content"] == "你好"
    assert body["usage"]["input_tokens"] == 3
    assert body["usage"]["output_tokens"] == 2
    # 响应、中间件请求头使用同一个请求标识，便于与审计账本交叉核对
    assert body["request_id"] == response.headers["X-Request-Id"]
    assert body["latency_ms"] >= 0
    assert body["attempts"] >= 1


def test_chat_rejects_stream_flag(client):
    response = client.post(
        "/chat/v1/llm",
        json={
            "model": "deepseek",
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 400
    body = response.json()
    assert body["error"] == "stream_not_supported"
    assert "/chat/v1/llm/stream" in body["message"]


def test_chat_rejects_unknown_field(client):
    response = client.post(
        "/chat/v1/llm",
        json={
            "model": "deepseek",
            "temperature": 0.7,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 422


def test_chat_unknown_prompt_template(client, monkeypatch):
    import app.routers.chat as chat_router
    from app.services import trace_service

    monkeypatch.setattr(chat_router, "gateway_provider", _FakeProvider())
    response = client.post(
        "/chat/v1/llm",
        json={
            "model": "deepseek",
            "messages": [{"role": "user", "content": "hi"}],
            "prompt": {"name": "not_exists", "version": "v1", "variables": {}},
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "unknown_prompt_template"

    # 预处理失败也要落账，且与响应头共用同一个请求标识
    request_id = response.headers["X-Request-Id"]
    trace = next(
        (item for item in trace_service.CALL_TRACES if item.request_id == request_id),
        None,
    )
    assert trace is not None
    assert trace.status == "failed"
    assert trace.error_code == "unknown_prompt_template"
    assert trace.actual_model is None
    assert trace.input_tokens is None
    assert trace.output_tokens is None
    assert trace.cost_usd is None


def test_chat_accepts_json_schema_response_format(client, monkeypatch):
    import app.routers.chat as chat_router

    captured = {}

    class _Provider:
        async def complete(
            self, request, model_config, timeout_seconds, output, *, request_id=None, candidates=None
        ):
            captured["output"] = output
            return "fake-model", '{"answer": "ok"}', Usage(input_tokens=1, output_tokens=1)

    monkeypatch.setattr(chat_router, "gateway_provider", _Provider())
    response = client.post(
        "/chat/v1/llm",
        json={
            "model": "deepseek",
            "messages": [{"role": "user", "content": "hi"}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": "answer",
                    "strict": True,
                    "schema": {"type": "object"},
                },
            },
        },
    )

    assert response.status_code == 200
    assert captured["output"].mode == "json_schema"
    assert captured["output"].schema == {"type": "object"}
    assert captured["output"].name == "answer"


def test_chat_accepts_json_object_response_format(client, monkeypatch):
    import app.routers.chat as chat_router

    captured = {}

    class _Provider:
        async def complete(
            self, request, model_config, timeout_seconds, output, *, request_id=None, candidates=None
        ):
            captured["output"] = output
            return "fake-model", '{"answer": "ok"}', Usage(input_tokens=1, output_tokens=1)

    monkeypatch.setattr(chat_router, "gateway_provider", _Provider())
    response = client.post(
        "/chat/v1/llm",
        json={
            "model": "deepseek",
            "messages": [{"role": "user", "content": "hi"}],
            "response_format": {"type": "json_object"},
        },
    )

    assert response.status_code == 200
    assert captured["output"].mode == "json_object"
    assert captured["output"].schema is None


def test_chat_rejects_json_schema_format_without_schema(client):
    response = client.post(
        "/chat/v1/llm",
        json={
            "model": "deepseek",
            "messages": [{"role": "user", "content": "hi"}],
            "response_format": {"type": "json_schema"},
        },
    )
    assert response.status_code == 422


def test_chat_stream_rejects_structured_output(client):
    from app.services import trace_service

    response = client.post(
        "/chat/v1/llm/stream",
        json={
            "model": "deepseek",
            "messages": [{"role": "user", "content": "hi"}],
            "response_format": {"type": "json_object"},
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "structured_output_not_supported"

    request_id = response.headers["X-Request-Id"]
    trace = next(
        (item for item in trace_service.CALL_TRACES if item.request_id == request_id),
        None,
    )
    assert trace is not None
    assert trace.error_code == "structured_output_not_supported"


# ─── SSE 终态处理 ───


def _collect_sse(source, request_id=None):
    """同步收集 SSE 帧；异常原样抛出，便于断言取消/断开行为。"""

    async def collect():
        return [frame async for frame in _sse_stream(source, request_id)]

    return asyncio.run(collect())


def _parse_frame(frame: str) -> dict:
    return json.loads(frame.removeprefix("data: ").strip())


def test_sse_success_terminal_emits_done():
    async def source():
        yield "你"
        yield "好"

    frames = _collect_sse(source())

    assert [_parse_frame(frame) for frame in frames[:-1]] == [
        {"token": "你"},
        {"token": "好"},
    ]
    assert frames[-1] == "data: [DONE]\n\n"


def test_sse_failure_before_first_token_keeps_error_code():
    async def source():
        raise GatewayError("UPSTREAM_TIMEOUT", "上游模型调用超时", 504)
        yield  # pragma: no cover - 使函数成为异步生成器

    frames = _collect_sse(source())

    assert len(frames) == 1
    payload = _parse_frame(frames[0])
    assert payload["error"] == "UPSTREAM_TIMEOUT"
    assert payload["terminal"] == "failed"
    # 失败终态不输出 [DONE]，避免客户端误判为完整响应
    assert all("[DONE]" not in frame for frame in frames)


def test_sse_error_frame_carries_request_id():
    async def source():
        raise GatewayError("UPSTREAM_TIMEOUT", "上游模型调用超时", 504)
        yield  # pragma: no cover

    frames = _collect_sse(source(), request_id="req-cross-check")

    payload = _parse_frame(frames[0])
    assert payload["request_id"] == "req-cross-check"


def test_sse_truncation_after_tokens_marks_truncated():
    async def source():
        yield "半"
        raise GatewayError("UPSTREAM_UNREACHABLE", "无法连接上游模型服务", 502)

    frames = _collect_sse(source())

    assert _parse_frame(frames[0]) == {"token": "半"}
    payload = _parse_frame(frames[1])
    assert payload["error"] == "UPSTREAM_UNREACHABLE"
    assert payload["terminal"] == "truncated"
    assert "[DONE]" not in "".join(frames)


def test_sse_unknown_exception_falls_back_to_unknown_terminal():
    async def source():
        yield "半"
        raise RuntimeError("boom")

    frames = _collect_sse(source())

    assert _parse_frame(frames[0]) == {"token": "半"}
    payload = _parse_frame(frames[-1])
    assert payload["error"] == "stream_unknown_error"
    assert payload["terminal"] == "unknown"
    assert "[DONE]" not in "".join(frames)


def test_sse_output_truncated_marks_truncated():
    """finish_reason=length 归因的终态即使已输出内容也标记为截断。"""

    async def source():
        yield "半"
        raise GatewayError(
            "OUTPUT_TRUNCATED",
            "输出达到长度上限被截断（finish_reason=length）",
            502,
            finish_reason="length",
        )

    frames = _collect_sse(source())

    payload = _parse_frame(frames[-1])
    assert payload["terminal"] == "truncated"
    assert payload["finish_reason"] == "length"
    assert "[DONE]" not in "".join(frames)


def test_sse_content_filter_marks_failed_even_after_tokens():
    """finish_reason=content_filter 是失败终态，不按「已输出即截断」处理。"""

    async def source():
        yield "半"
        raise GatewayError(
            "CONTENT_FILTERED",
            "输出被上游安全策略拦截（finish_reason=content_filter）",
            422,
            finish_reason="content_filter",
        )

    frames = _collect_sse(source())

    payload = _parse_frame(frames[-1])
    assert payload["terminal"] == "failed"
    assert payload["finish_reason"] == "content_filter"
    assert "[DONE]" not in "".join(frames)


def test_sse_client_disconnect_closes_upstream():
    state = {"closed": False}

    async def source():
        try:
            yield "半"
            await asyncio.sleep(3600)
        finally:
            state["closed"] = True

    async def consume_then_disconnect():
        generator = _sse_stream(source())
        assert (await generator.__anext__()) == 'data: {"token": "半"}\n\n'
        # 模拟客户端断开：关闭下游生成器，应触发上游清理
        await generator.aclose()

    asyncio.run(consume_then_disconnect())

    assert state["closed"] is True
