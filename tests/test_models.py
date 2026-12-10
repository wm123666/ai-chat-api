import uuid


def test_model_setting_crud(client):
    group = f"it-{uuid.uuid4().hex[:8]}"
    created = client.post(
        "/models/create",
        json={
            "model_group": group,
            "model_name": "deepseek-chat",
            "provider": "deepseek",
            "api_key": "sk-test",
            "base_url": "https://api.deepseek.com/v1",
            "is_primary": 1,
            "weight": 100,
        },
    )
    assert created.status_code == 200, created.text
    model_id = created.json()["id"]
    try:
        listed = client.get(f"/models/query/{group}")
        assert listed.status_code == 200
        assert any(item["id"] == model_id for item in listed.json())

        updated = client.put(f"/models/models/{model_id}", json={"weight": 50})
        assert updated.status_code == 200
        assert updated.json()["weight"] == 50
    finally:
        assert client.delete(f"/models/models/{model_id}").status_code == 204
