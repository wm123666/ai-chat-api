import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app.models.model_config import ModelConfig
from app.models.request import LLMRequest
from app.models.usage import Usage
from app.providers.gateway import LLMGateway


def _setting(model_name: str, provider: str = "fake") -> SimpleNamespace:
    return SimpleNamespace(
        id=f"{model_name}-{uuid.uuid4().hex[:8]}",
        model_name=model_name,
        provider=provider,
        api_key="k",
        base_url=None,
        is_primary=1,
        extra_params={},
    )


class _FakeAdapter:
    """无状态假适配器，把调用委派给 behavior 并记录实际尝试的模型名。"""

    def __init__(self, behavior):
        self.calls: list[str] = []
        self._behavior = behavior

    async def complete(
        self, request, model_setting, model_config, timeout_seconds, output
    ):
        self.calls.append(model_setting.model_name)
        content = await self._behavior(model_setting.model_name, len(self.calls))
        return content, Usage(input_tokens=1, output_tokens=1)

    async def stream(
        self, request, model_setting, model_config, timeout_seconds, output, sink
    ):
        self.calls.append(model_setting.model_name)
        yield "ok"


async def _ok(model_name: str, attempt: int) -> str:
    return "ok"


def _gateway(candidates, adapter, get_adapter=None):
    gateway = LLMGateway()
    gateway._resolve_candidates = lambda requested_model: candidates
    gateway._get_adapter = get_adapter or (lambda model_setting: adapter)
    return gateway


def _request():
    return LLMRequest(model="prod-chat", messages=[{"role": "user", "content": "hi"}])


def _run(gateway):
    return asyncio.run(
        gateway.complete(_request(), ModelConfig(supports_structured_output=True), 5, None)
    )


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    """测试中跳过真实退避等待，只验证重试顺序与次数。"""
    import app.providers.gateway as gateway_module

    async def _fake_sleep(attempt: int) -> None:
        return None

    monkeypatch.setattr(gateway_module, "sleep_backoff", _fake_sleep)


def test_same_model_retries_before_switching_backup(client):
    primary = _setting("primary-model")

    async def behavior(model_name: str, attempt: int) -> str:
        if attempt < 3:
            raise TimeoutError("transient")
        return "done"

    adapter = _FakeAdapter(behavior)
    model_name, content, _ = _run(_gateway([primary], adapter))

    assert adapter.calls == ["primary-model"] * 3
    assert model_name == "primary-model"
    assert content == "done"


def test_exhausted_retries_switch_to_backup(client):
    primary = _setting("primary-model")
    backup = _setting("backup-model")

    async def behavior(model_name: str, attempt: int) -> str:
        if model_name == "primary-model":
            raise TimeoutError("still down")
        return "backup-ok"

    adapter = _FakeAdapter(behavior)
    model_name, content, _ = _run(_gateway([primary, backup], adapter))

    # 主模型 3 次（含首次）全部失败后才切换备用模型
    assert adapter.calls == ["primary-model"] * 3 + ["backup-model"]
    assert model_name == "backup-model"
    assert content == "backup-ok"


def test_non_retryable_error_raises_without_retry(client):
    primary = _setting("primary-model")

    async def behavior(model_name: str, attempt: int) -> str:
        raise ValueError("bad request")

    adapter = _FakeAdapter(behavior)
    with pytest.raises(ValueError):
        _run(_gateway([primary], adapter))

    assert adapter.calls == ["primary-model"]


class _FakeStatusError(Exception):
    """模拟带 HTTP 状态码的供应商异常。"""

    def __init__(self, status_code: int):
        super().__init__(f"http {status_code}")
        self.status_code = status_code


def test_5xx_is_retried_then_succeeds(client):
    primary = _setting("primary-model")

    async def behavior(model_name: str, attempt: int) -> str:
        if attempt < 3:
            raise _FakeStatusError(503)
        return "ok"

    adapter = _FakeAdapter(behavior)
    model_name, content, _ = _run(_gateway([primary], adapter))

    assert adapter.calls == ["primary-model"] * 3
    assert (model_name, content) == ("primary-model", "ok")


def test_429_is_retryable(client):
    primary = _setting("primary-model")

    async def behavior(model_name: str, attempt: int) -> str:
        if attempt == 1:
            raise _FakeStatusError(429)
        return "ok"

    adapter = _FakeAdapter(behavior)
    model_name, _, _ = _run(_gateway([primary], adapter))

    assert adapter.calls == ["primary-model", "primary-model"]
    assert model_name == "primary-model"


def test_auth_failure_is_not_retried(client):
    from app.core.errors import GatewayError

    primary = _setting("primary-model")

    async def behavior(model_name: str, attempt: int) -> str:
        raise _FakeStatusError(401)

    adapter = _FakeAdapter(behavior)
    with pytest.raises(GatewayError) as exc_info:
        _run(_gateway([primary], adapter))

    assert exc_info.value.code == "AUTH_FAILED"
    assert adapter.calls == ["primary-model"]


def test_caller_fixable_4xx_keeps_status_code(client):
    """上游把请求判为非法时保留 4xx，调用方能从状态码判断需自行修正。"""
    from app.core.errors import GatewayError

    primary = _setting("primary-model")

    async def behavior(model_name: str, attempt: int) -> str:
        raise _FakeStatusError(400)

    adapter = _FakeAdapter(behavior)
    with pytest.raises(GatewayError) as exc_info:
        _run(_gateway([primary], adapter))

    assert exc_info.value.code == "UPSTREAM_HTTP_ERROR"
    assert exc_info.value.status_code == 400
    assert adapter.calls == ["primary-model"]


def test_non_caller_fixable_4xx_still_maps_to_bad_gateway(client):
    """网关侧原因（如上游 404）仍折叠为 502，避免误导调用方改请求。"""
    from app.core.errors import GatewayError

    primary = _setting("primary-model")

    async def behavior(model_name: str, attempt: int) -> str:
        raise _FakeStatusError(404)

    adapter = _FakeAdapter(behavior)
    with pytest.raises(GatewayError) as exc_info:
        _run(_gateway([primary], adapter))

    assert exc_info.value.code == "UPSTREAM_HTTP_ERROR"
    assert exc_info.value.status_code == 502


def test_unregistered_provider_skips_to_next_candidate(client):
    """单个候选的 provider 未注册时，不应中断整条候选链。"""
    from app.providers import get_provider

    broken = _setting("broken-model", provider="not-registered")
    healthy = _setting("healthy-model")
    adapter = _FakeAdapter(_ok)

    def get_adapter(model_setting):
        if model_setting.provider == "not-registered":
            return get_provider(model_setting.provider)
        return adapter

    model_name, content, _ = _run(
        _gateway([broken, healthy], adapter, get_adapter=get_adapter)
    )

    assert model_name == "healthy-model"
    assert content == "ok"
    assert adapter.calls == ["healthy-model"]


def test_unregistered_provider_skips_to_next_candidate_in_stream(client):
    """流式编排同样应在适配器不可用时切到下一个候选。"""
    from app.providers import get_provider

    broken = _setting("broken-model", provider="not-registered")
    healthy = _setting("healthy-model")
    adapter = _FakeAdapter(_ok)

    def get_adapter(model_setting):
        if model_setting.provider == "not-registered":
            return get_provider(model_setting.provider)
        return adapter

    gateway = _gateway([broken, healthy], adapter, get_adapter=get_adapter)

    async def collect():
        return [
            piece
            async for piece in gateway.stream(
                _request(), ModelConfig(supports_structured_output=True), 5, None
            )
        ]

    assert asyncio.run(collect()) == ["ok"]
    assert adapter.calls == ["healthy-model"]


def test_all_providers_unregistered_raises(client):
    from app.core.errors import GatewayError
    from app.providers import get_provider

    broken = _setting("broken-model", provider="not-registered")
    adapter = _FakeAdapter(_ok)
    gateway = _gateway(
        [broken],
        adapter,
        get_adapter=lambda model_setting: get_provider(model_setting.provider),
    )

    with pytest.raises(GatewayError) as exc_info:
        _run(gateway)

    assert exc_info.value.code == "PROVIDER_NOT_SUPPORTED"
