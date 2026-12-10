import uuid


def test_prompt_template_lifecycle(client):
    name = f"it_{uuid.uuid4().hex[:8]}"
    payload = {"name": name, "version": "v1", "template": "你好 {{ who }}"}

    created = client.post("/api/prompts", json=payload)
    assert created.status_code == 201
    template_id = created.json()["id"]
    try:
        assert client.post("/api/prompts", json=payload).status_code == 409

        missing_var = client.post(
            "/api/prompts/render",
            json={"name": name, "version": "v1", "variables": {}},
        )
        assert missing_var.status_code == 400
        assert missing_var.json()["error"] == "missing_prompt_variable"

        rendered = client.post(
            "/api/prompts/render",
            json={"name": name, "version": "v1", "variables": {"who": "世界"}},
        )
        assert rendered.status_code == 200
        assert rendered.json()["content"] == "你好 世界"
        assert rendered.json()["variables_used"] == ["who"]

        updated = client.put(f"/api/prompts/{template_id}", json={"is_active": False})
        assert updated.status_code == 200
        assert updated.json()["is_active"] is False

        disabled = client.post(
            "/api/prompts/render",
            json={"name": name, "version": "v1", "variables": {"who": "世界"}},
        )
        assert disabled.status_code == 404
    finally:
        client.delete(f"/api/prompts/{template_id}")


def test_invalid_jinja_template_rejected(client):
    response = client.post(
        "/api/prompts",
        json={
            "name": f"bad_{uuid.uuid4().hex[:8]}",
            "version": "v1",
            "template": "{% if x %}",
        },
    )
    assert response.status_code == 400
    assert response.json()["error"] == "invalid_prompt_template"


def test_prompt_pages_render(client):
    assert client.get("/prompts").status_code == 200
    assert client.get("/prompts/new").status_code == 200
