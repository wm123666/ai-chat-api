"""模型能力配置：描述单次调用可用的结构化输出能力。"""

from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class ModelConfig:
    """单个模型的能力声明，由路由层按调用方式构造。"""

    supports_structured_output: bool
    structured_output_mode: Literal["json_schema", "json_object"] = "json_schema"
