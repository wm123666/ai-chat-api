"""传输层模型目标：从数据库配置中抽取的最小值对象。

适配器只依赖本对象，不感知 SQLAlchemy ORM，便于测试与替换配置来源。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ModelTarget:
    """一次调用可用的模型与鉴权配置快照。"""

    id: str
    model_name: str
    provider: str | None
    api_key: str
    base_url: str | None = None
    extra_params: dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_setting(cls, setting: Any) -> "ModelTarget":
        """从 ORM ModelSetting（或同结构对象）构建不可变快照。"""
        return cls(
            id=setting.id,
            model_name=setting.model_name,
            provider=getattr(setting, "provider", None),
            api_key=setting.api_key,
            base_url=setting.base_url,
            extra_params=getattr(setting, "extra_params", None) or {},
        )
