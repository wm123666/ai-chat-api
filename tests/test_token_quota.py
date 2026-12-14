"""模型级 Token 配额预检：窗口计算、候选过滤与全量耗尽拒绝。"""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.core.errors import GatewayError
from app.models.request import LLMRequest
from app.routers import chat


def _request() -> LLMRequest:
    return LLMRequest(model="prod-chat", messages=[{"role": "user", "content": "hi"}])


def _setting(model_name: str, token_quota: int | None = None, quota_period: str = "daily"):
    return SimpleNamespace(
        id=f"{model_name}-{uuid.uuid4().hex[:6]}",
        model_name=model_name,
        provider="deepseek",
        api_key="sk-test",
        base_url=None,
        extra_params={},
        is_primary=1,
        weight=100,
        token_quota=token_quota,
        quota_period=quota_period,
    )


def test_quota_window_start_by_period():
    """daily 当日零点、monthly 当月一号零点、total 累计不设起点。"""
    now = datetime(2026, 12, 14, 9, 30, tzinfo=timezone.utc)
    assert chat._quota_window_start("daily", now) == datetime(
        2026, 12, 14, tzinfo=timezone.utc
    )
    assert chat._quota_window_start("monthly", now) == datetime(
        2026, 12, 1, tzinfo=timezone.utc
    )
    assert chat._quota_window_start("total", now) is None
    # 未配置或非法周期按当日处理
    assert chat._quota_window_start(None, now) == datetime(
        2026, 12, 14, tzinfo=timezone.utc
    )


def test_exhausted_candidate_is_skipped(monkeypatch):
    """主模型配额耗尽时被剔除，由备用模型继续服务。"""
    primary = _setting("primary-model", token_quota=1000)
    backup = _setting("backup-model", token_quota=1000)
    monkeypatch.setattr(chat, "_candidate_settings", lambda request: [primary, backup])
    monkeypatch.setattr(
        chat,
        "_used_tokens",
        lambda model_name, since: 1000 if model_name == "primary-model" else 20,
    )

    candidates = chat._resolve_quota_candidates("rid", _request())

    assert [c.model_name for c in candidates] == ["backup-model"]


def test_unlimited_candidate_does_not_query_usage(monkeypatch):
    """未配置配额的模型不查询用量，直接保留。"""
    calls: list[str] = []

    def _record(model_name: str, since):
        calls.append(model_name)
        return 0

    monkeypatch.setattr(chat, "_candidate_settings", lambda request: [_setting("free-model")])
    monkeypatch.setattr(chat, "_used_tokens", _record)

    candidates = chat._resolve_quota_candidates("rid", _request())

    assert [c.model_name for c in candidates] == ["free-model"]
    assert calls == []


def test_all_candidates_exhausted_raises(monkeypatch):
    """全部候选配额耗尽：不发起上游调用，直接返回 429 并落账。"""
    traces: list[tuple] = []
    monkeypatch.setattr(
        chat,
        "_candidate_settings",
        lambda request: [_setting("a", token_quota=10), _setting("b", token_quota=10)],
    )
    monkeypatch.setattr(chat, "_used_tokens", lambda model_name, since: 10)
    monkeypatch.setattr(
        chat,
        "record_preprocessing_failure",
        lambda request_id, model, prompt, code: traces.append((request_id, code)),
    )

    with pytest.raises(GatewayError) as exc:
        chat._resolve_quota_candidates("rid", _request())

    assert exc.value.code == "TOKEN_QUOTA_EXCEEDED"
    assert exc.value.status_code == 429
    assert traces == [("rid", "TOKEN_QUOTA_EXCEEDED")]


def test_unknown_model_group_keeps_gateway_404(monkeypatch):
    """模型组不存在时不做配额拦截，交由网关返回 MODEL_NOT_FOUND。"""
    monkeypatch.setattr(chat, "_candidate_settings", lambda request: [])

    assert chat._resolve_quota_candidates("rid", _request()) is None


def test_quota_limit_parsing():
    """脏值与非正数按不限额处理，避免错误配置把调用链限死。"""
    assert chat._quota_limit(1000) == 1000
    assert chat._quota_limit("2000") == 2000
    assert chat._quota_limit(0) is None
    assert chat._quota_limit(-5) is None
    assert chat._quota_limit(None) is None
    assert chat._quota_limit("abc") is None
