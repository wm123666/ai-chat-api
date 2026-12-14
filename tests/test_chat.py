from app.models.usage import Usage


class _FakeProvider:
    """替代真实供应商调用，避免测试触网。"""

    async def complete(self, request, model_config, timeout_seconds, output):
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


def test_chat_accepts_json_schema_response_format(client, monkeypatch):
    import app.routers.chat as chat_router

    captured = {}

    class _Provider:
        async def complete(self, request, model_config, timeout_seconds, output):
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
        async def complete(self, request, model_config, timeout_seconds, output):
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
