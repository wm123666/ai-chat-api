"""供应商适配器注册表：编排层按候选模型的 provider 名称取传输实现。

当前登记两类适配器：
- `OpenAICompatibleProvider`：OpenAI Chat Completions / Responses 协议；
- `AzureOpenAIProvider`：协议相同，但鉴权使用 api-key 头与 api-version 查询参数。

未来接入其它协议时，只需实现 `Provider`（可选 `ResponsesCapable`）并在此注册，
`LLMGateway` 与路由层均无需改动。provider 名称统一按去空格、小写匹配。
"""

from ..core.errors import GatewayError
from .azure_openai import AzureOpenAIProvider
from .openai_compatible import OpenAICompatibleProvider
from .protocol import Provider

_DEFAULT_PROVIDER: Provider = OpenAICompatibleProvider()
_AZURE_PROVIDER: Provider = AzureOpenAIProvider()
_ADAPTERS: dict[str, Provider] = {}

# OpenAI 兼容协议覆盖的供应商名称，均指向同一个无状态默认适配器
for _name in ("openai", "deepseek", "openai-compatible"):
    _ADAPTERS[_name] = _DEFAULT_PROVIDER
_ADAPTERS["azure-openai"] = _AZURE_PROVIDER


def _normalize(name: str) -> str:
    return name.strip().lower()


def register_provider(name: str, provider: Provider) -> None:
    """注册（或覆盖）某个供应商的适配器。"""
    _ADAPTERS[_normalize(name)] = provider


def is_provider_registered(name: str | None) -> bool:
    """判断供应商名称是否已注册，供配置入口做前置校验。"""
    return name is not None and _normalize(name) in _ADAPTERS


def get_provider(name: str | None = None) -> Provider:
    """按供应商名称取适配器。

    name 为 None 时返回默认 OpenAI 兼容实现（用于未声明 provider 的兜底）；
    显式声明了 provider 但未注册时，抛出可见错误，避免静默走错协议。
    """
    if name is None:
        return _DEFAULT_PROVIDER
    key = _normalize(name)
    if key not in _ADAPTERS:
        raise GatewayError(
            "PROVIDER_NOT_SUPPORTED", f"未注册的供应商适配器：{name}", 501
        )
    return _ADAPTERS[key]
