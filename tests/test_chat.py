from app.models.usage import Usage


class _FakeProvider:
    """替代真实供应商调用，避免测试触网。"""

    async def complete(self, request, model_config, timeout_seconds, response_schema):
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
    assert body["usage"] == {"input_tokens": 3, "output_tokens": 2}
    assert body["latency_ms"] >= 0
    assert body["attempts"] >= 1


def test_chat_stream_flag_returns_sse_frames(client, monkeypatch):
    import app.routers.chat as chat_router

    class _StreamProvider:
        async def stream(self, request, model_config, timeout_seconds, response_schema):
            yield "he"
            yield "llo"

    monkeypatch.setattr(chat_router, "gateway_provider", _StreamProvider())
    response = client.post(
        "/chat/v1/llm",
        json={
            "model": "deepseek",
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == (
        'data: {"token": "he"}\n\n'
        'data: {"token": "llo"}\n\n'
        "data: [DONE]\n\n"
    )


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


def test_responses_endpoint_returns_content_and_usage(client, monkeypatch):
    import app.routers.chat as chat_router
    from app.models.usage import Usage

    class FakeProvider:
        async def complete_responses(self, request, model_config, timeout_seconds, response_schema):
            return "gpt-4o-mini", "响应内容", Usage(input_tokens=2, output_tokens=1)

    monkeypatch.setattr(chat_router, "gateway_provider", FakeProvider())
    response = client.post(
        "/chat/v1/responses",
        json={"model": "deepseek", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["model"] == "gpt-4o-mini"
    assert body["content"] == "响应内容"
    assert body["usage"] == {"input_tokens": 2, "output_tokens": 1}
    assert body["latency_ms"] >= 0


def test_responses_stream_endpoint_passes_through_chunks(client, monkeypatch):
    import app.routers.chat as chat_router

    class FakeProvider:
        async def stream_responses(self, request, model_config, timeout_seconds, response_schema):
            yield "he"
            yield "llo"

    monkeypatch.setattr(chat_router, "gateway_provider", FakeProvider())
    response = client.post(
        "/chat/v1/responses/stream",
        json={"model": "deepseek", "messages": [{"role": "user", "content": "hi"}]},
    )
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == (
        'data: {"token": "he"}\n\n'
        'data: {"token": "llo"}\n\n'
        "data: [DONE]\n\n"
    )


def test_responses_endpoint_rejects_stream_flag(client):
    response = client.post(
        "/chat/v1/responses",
        json={
            "model": "deepseek",
            "stream": True,
            "messages": [{"role": "user", "content": "hi"}],
        },
    )
    assert response.status_code == 400
