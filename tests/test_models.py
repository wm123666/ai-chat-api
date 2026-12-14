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


def test_resolve_candidates_routes_by_model_group_only(client):
    """request.model 只按 model_group 匹配：组内主模型优先，model_name 不再参与路由。"""
    from app.config import get_settings

    group = f"it-{uuid.uuid4().hex[:8]}"
    primary_name = f"primary-{uuid.uuid4().hex[:8]}"
    backup_name = f"backup-{uuid.uuid4().hex[:8]}"
    model_ids = []
    for model_name, is_primary, weight in (
        (primary_name, 1, 10),
        (backup_name, 0, 999),
    ):
        created = client.post(
            "/models/create",
            json={
                "model_group": group,
                "model_name": model_name,
                "provider": "deepseek",
                "api_key": "sk-test",
                "is_primary": is_primary,
                "weight": weight,
            },
        )
        assert created.status_code == 200, created.text
        model_ids.append(created.json()["id"])

    try:
        settings = get_settings()
        candidates = settings.resolve_candidates(group)
        # 主模型优先，即使备用模型权重更高
        assert [c.model_name for c in candidates] == [primary_name, backup_name]
        # 物理模型名不再作为路由入口
        assert settings.resolve_candidates(primary_name) == []
        # 未知模型组返回空列表，由网关报 MODEL_NOT_FOUND
        assert settings.resolve_candidates(f"unknown-{group}") == []
    finally:
        for model_id in model_ids:
            assert client.delete(f"/models/models/{model_id}").status_code == 204

