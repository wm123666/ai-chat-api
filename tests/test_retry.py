import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.models.model_config import ModelConfig
from app.models.request import LLMRequest


def _setting(model_name: str, primary: int = 1):
    return SimpleNamespace(
        id=f"{model_name}-{uuid.uuid4().hex[:8]}",
        model_name=model_name,
        api_key="k",
        base_url=None,
        is_primary=primary,
        extra_params={},
    )


def _provider(candidates, create):
    from app.providers.openai_compatible import OpenAICompatibleProvider

    provider = OpenAICompatibleProvider()
    provider._get_candidates = lambda: candidates
    provider._resolve_candidates = lambda requested_model: candidates
    provider._build_client = lambda setting: (
        SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create))),
        setting.model_name,
    )
    return provider


def _request():
    return LLMRequest(model="prod-chat", messages=[{"role": "user", "content": "hi"}])


def _ok_response(text: str = "ok"):
    return SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(content=text))],
        usage=SimpleNamespace(prompt_tokens=1, completion_tokens=1),
    )


def _run(provider):
    return asyncio.run(
        provider.complete(_request(), ModelConfig(supports_structured_output=True), 5, None)
    )


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """测试中跳过真实退避等待，只验证重试顺序与次数。"""
    import app.providers.openai_compatible as provider_module

    async def _fake_sleep(attempt: int) -> None:
        return None

    monkeypatch.setattr(provider_module, "sleep_backoff", _fake_sleep)


def test_same_model_retries_before_switching_backup(client):
    primary = _setting("primary-model")
    calls: list[str] = []

    async def create(**kwargs):
        calls.append(kwargs["model"])
        if len(calls) < 3:
            raise TimeoutError("transient")
        return _ok_response("done")

    model_name, content, _ = _run(_provider([primary], create))

    assert calls == ["primary-model"] * 3
    assert model_name == "primary-model"
    assert content == "done"


def test_exhausted_retries_switch_to_backup(client):
    primary = _setting("primary-model")
    backup = _setting("backup-model", primary=0)
    calls: list[str] = []

    async def create(**kwargs):
        calls.append(kwargs["model"])
        if kwargs["model"] == "primary-model":
            raise TimeoutError("still down")
        return _ok_response("backup-ok")

    model_name, content, _ = _run(_provider([primary, backup], create))

    # 主模型 3 次（含首次）全部失败后才切换备用模型
    assert calls == ["primary-model"] * 3 + ["backup-model"]
    assert model_name == "backup-model"
    assert content == "backup-ok"


def test_non_retryable_error_raises_without_retry(client):
    primary = _setting("primary-model")
    calls: list[str] = []

    async def create(**kwargs):
        calls.append(kwargs["model"])
        raise ValueError("bad request")

    with pytest.raises(ValueError):
        _run(_provider([primary], create))

    assert calls == ["primary-model"]
