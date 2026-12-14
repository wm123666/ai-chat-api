"""模型能力配置：描述单次调用可用的结构化输出能力与传输协议。"""

from dataclasses import dataclass
from typing import Any, Literal

# 上游协议：Chat Completions / Responses，对外不暴露，仅由网关按模型配置内部选择
LLMProtocol = Literal["chat", "responses"]


@dataclass(frozen=True)
class ModelConfig:
    """单个模型的能力声明，由路由层按调用方式构造。"""

    supports_structured_output: bool
    protocol: LLMProtocol = "chat"

    @classmethod
    def from_extra_params(
        cls, extra_params: dict[str, Any] | None, default: "ModelConfig"
    ) -> "ModelConfig":
        """按模型的 `extra_params` 覆盖能力声明，未配置时沿用请求级默认值。

        支持在 model_settings.extra_params 中声明：
            {"supports_structured_output": true,
             "protocol": "responses"}
        """
        extra = extra_params or {}
        supports = _as_bool(
            extra.get("supports_structured_output"), default.supports_structured_output
        )
        protocol = extra.get("protocol")
        if protocol not in ("chat", "responses"):
            protocol = default.protocol
        return cls(
            supports_structured_output=supports,
            protocol=protocol,
        )


def _as_bool(value: object, default: bool) -> bool:
    """解析 JSON 配置里的布尔值，兼容 true/"true"/1 等写法。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(value, (int, float)):
        return bool(value)
    return default
