"""供应商适配器注册表：路由层按 provider 名称取实现，不再硬编码具体类。

当前所有供应商都兼容 OpenAI 协议，统一由 `OpenAICompatibleProvider` 承接；
未来接入非 OpenAI 协议的供应商时，只需注册新的适配器，路由层无需改动。
"""

from .openai_compatible import OpenAICompatibleProvider
from .protocol import Provider

_DEFAULT_PROVIDER: Provider = OpenAICompatibleProvider()
_ADAPTERS: dict[str, Provider] = {}

# OpenAI 兼容协议覆盖的供应商名称，均指向同一个默认适配器
for _name in ("openai", "deepseek", "openai-compatible", "azure-openai"):
    _ADAPTERS[_name] = _DEFAULT_PROVIDER


def register_provider(name: str, provider: Provider) -> None:
    """注册（或覆盖）某个供应商的适配器。"""
    _ADAPTERS[name] = provider


def get_provider(name: str | None = None) -> Provider:
    """按供应商名称取适配器；未登记的名称回退到默认 OpenAI 兼容实现。"""
    if name is None:
        return _DEFAULT_PROVIDER
    return _ADAPTERS.get(name, _DEFAULT_PROVIDER)
