"""模型能力配置：描述单次调用可用的结构化输出能力。"""

from dataclasses import dataclass
from typing import Any, Literal

StructuredOutputMode = Literal["json_schema", "json_object"]


@dataclass(frozen=True)
class ModelConfig:
    """单个模型的能力声明，由路由层按调用方式构造。"""

    supports_structured_output: bool
    structured_output_mode: StructuredOutputMode = "json_schema"

    @classmethod
    def from_extra_params(
        cls, extra_params: dict[str, Any] | None, default: "ModelConfig"
    ) -> "ModelConfig":
        """按模型的 `extra_params` 覆盖能力声明，未配置时沿用请求级默认值。

        支持在 model_settings.extra_params 中声明：
            {"supports_structured_output": true, "structured_output_mode": "json_object"}
        """
        extra = extra_params or {}
        supports = _as_bool(
            extra.get("supports_structured_output"), default.supports_structured_output
        )
        mode = extra.get("structured_output_mode")
        if mode not in ("json_schema", "json_object"):
            mode = default.structured_output_mode
        return cls(supports_structured_output=supports, structured_output_mode=mode)


def _as_bool(value: object, default: bool) -> bool:
    """解析 JSON 配置里的布尔值，兼容 true/"true"/1 等写法。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(value, (int, float)):
        return bool(value)
    return default
