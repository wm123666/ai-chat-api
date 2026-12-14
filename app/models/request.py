from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .message import Message, PromptSelection

# 结构化输出的约束方式，由调用方的 response_format.type 决定
StructuredOutputMode = Literal["json_schema", "json_object"]


class JSONSchemaSpec(BaseModel):
    """OpenAI 兼容的 `response_format.json_schema` 配置。"""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: str = Field(default="agent_response", min_length=1, max_length=64)
    strict: bool = True
    # 上游字段名为 schema；改用具名属性避免与 BaseModel.schema 冲突
    schema_: dict[str, Any] = Field(alias="schema")


class ResponseFormat(BaseModel):
    """调用方显式声明的输出格式，语义与 OpenAI `response_format` 对齐。"""

    model_config = ConfigDict(extra="forbid")

    type: Literal["text", "json_object", "json_schema"]
    json_schema: JSONSchemaSpec | None = None

    @model_validator(mode="after")
    def check_json_schema(self) -> "ResponseFormat":
        if self.type == "json_schema" and self.json_schema is None:
            raise ValueError("response_format.type 为 json_schema 时必须提供 json_schema")
        if self.type != "json_schema" and self.json_schema is not None:
            raise ValueError("json_schema 只能与 response_format.type=json_schema 搭配使用")
        return self


@dataclass(frozen=True)
class StructuredOutput:
    """网关内部的结构化输出意图，由 `response_format` 归一化而来。

    `json_schema` 模式携带待校验的 Schema；`json_object` 只要求合法 JSON，不带 Schema。
    """

    mode: StructuredOutputMode
    schema: dict[str, Any] | None = None
    name: str = "agent_response"
    strict: bool = True


class LLMRequest(BaseModel):
    """统一 Gateway 请求协议，并在 HTTP 入口拦截不合法组合和字段。"""
    model_config = ConfigDict(extra="forbid")

    model: str = Field(min_length=1, max_length=100)
    messages: list[Message] = Field(min_length=1, max_length=100)
    stream: bool = False
    response_format: ResponseFormat | None = None
    timeout_seconds: float = Field(default=30, gt=0, le=120)
    prompt: PromptSelection | None = None

    @model_validator(mode="after")
    def check_supported_combination(self) -> "LLMRequest":
        if self.stream and self.structured_output() is not None:
            raise ValueError("stream 与结构化输出（response_format）不能同时使用")
        return self

    def structured_output(self) -> StructuredOutput | None:
        """把 response_format 归一化为内部结构化输出描述。"""
        if self.response_format is None:
            return None
        fmt = self.response_format
        if fmt.type == "text":
            return None
        if fmt.type == "json_schema" and fmt.json_schema is not None:
            spec = fmt.json_schema
            return StructuredOutput(
                mode="json_schema",
                schema=spec.schema_,
                name=spec.name,
                strict=spec.strict,
            )
        return StructuredOutput(mode="json_object")
