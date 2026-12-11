import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.core.rate_limiter import ModelRateLimiter, RateLimitPolicy


def _limiter(**kwargs) -> ModelRateLimiter:
    return ModelRateLimiter(RateLimitPolicy(**kwargs))


def test_concurrency_limit_blocks_until_release():
    limiter = _limiter(tpm=None, tps=None, max_concurrency=1)
    assert limiter.try_acquire() is True
    assert limiter.try_acquire() is False
    limiter.release()
    assert limiter.try_acquire() is True


def test_tps_window_recovers_after_one_second():
    limiter = _limiter(tpm=None, tps=2, max_concurrency=None)
    assert limiter.try_acquire(now=0.0) is True
    assert limiter.try_acquire(now=0.1) is True
    assert limiter.try_acquire(now=0.5) is False
    # 0.0 与 0.1 两次请求已滑出 1 秒窗口
    assert limiter.try_acquire(now=1.2) is True


def test_tpm_blocks_after_budget_consumed():
    limiter = _limiter(tpm=100, tps=None, max_concurrency=None)
    assert limiter.try_acquire(now=0.0) is True
    limiter.release(tokens=120, now=0.0)
    assert limiter.try_acquire(now=1.0) is False
    # 超过 60 秒后 token 事件滑出窗口，重新放行
    assert limiter.try_acquire(now=61.0) is True


def test_unlimited_policy_never_blocks():
    limiter = _limiter()
    assert all(limiter.try_acquire() for _ in range(50))


def test_policy_ignores_invalid_values():
    policy = RateLimitPolicy.from_extra_params(
        {"tpm": "abc", "tps": 0, "max_concurrency": 3}
    )
    assert (policy.tpm, policy.tps, policy.max_concurrency) == (None, None, 3)


def test_primary_rate_limited_falls_back_to_backup(client):
    """主模型并发占满时应跳过主模型，直接使用备用模型。"""
    from app.core.rate_limiter import get_limiter
    from app.models.request import LLMRequest
    from app.models.model_config import ModelConfig
    from app.models.usage import Usage
    from app.providers.gateway import LLMGateway

    primary = SimpleNamespace(
        id=f"primary-{uuid.uuid4().hex[:8]}",
        model_name="deepseek-chat",
        api_key="k",
        base_url=None,
        extra_params={"max_concurrency": 1},
    )
    backup = SimpleNamespace(
        id=f"backup-{uuid.uuid4().hex[:8]}",
        model_name="gpt-4o-mini",
        api_key="k",
        base_url=None,
        extra_params={},
    )
    # 占满主模型的并发名额，模拟它正在处理请求
    limiter = get_limiter(primary)
    assert limiter.try_acquire() is True

    called_models: list[str] = []

    class FakeAdapter:
        async def complete(
            self, request, model_setting, model_config, timeout_seconds, response_schema
        ):
            called_models.append(model_setting.model_name)
            return "ok", Usage(input_tokens=1, output_tokens=1)

    adapter = FakeAdapter()
    gateway = LLMGateway()
    gateway._resolve_candidates = lambda requested_model: [primary, backup]
    gateway._get_adapter = lambda model_setting: adapter
    request = LLMRequest(model="deepseek", messages=[{"role": "user", "content": "hi"}])
    try:
        model_name, content, _ = asyncio.run(
            gateway.complete(request, ModelConfig(supports_structured_output=True), 5, None)
        )
    finally:
        limiter.release()

    assert model_name == "gpt-4o-mini"
    assert content == "ok"
    assert called_models == ["gpt-4o-mini"]


def test_all_candidates_rate_limited_returns_429(client):
    from app.core.errors import GatewayError
    from app.core.rate_limiter import get_limiter
    from app.models.request import LLMRequest
    from app.models.model_config import ModelConfig
    from app.models.usage import Usage
    from app.providers.gateway import LLMGateway

    candidates = [
        SimpleNamespace(
            id=f"limited-{uuid.uuid4().hex[:8]}",
            model_name="deepseek-chat",
            api_key="k",
            base_url=None,
            extra_params={"max_concurrency": 1},
        )
    ]
    limiter = get_limiter(candidates[0])
    assert limiter.try_acquire() is True

    class FakeAdapter:
        async def complete(
            self, request, model_setting, model_config, timeout_seconds, response_schema
        ):
            raise AssertionError("限流模型不应发生真实调用")

    gateway = LLMGateway()
    gateway._resolve_candidates = lambda requested_model: candidates
    gateway._get_adapter = lambda model_setting: FakeAdapter()
    request = LLMRequest(model="deepseek", messages=[{"role": "user", "content": "hi"}])
    try:
        with pytest.raises(GatewayError) as exc_info:
            asyncio.run(
                gateway.complete(request, ModelConfig(supports_structured_output=True), 5, None)
            )
    finally:
        limiter.release()

    assert exc_info.value.code == "RATE_LIMITED"
    assert exc_info.value.status_code == 429
