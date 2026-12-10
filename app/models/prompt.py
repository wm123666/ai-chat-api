from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field


class PromptTemplateCreate(BaseModel):
    """新建模板入参，name + version 组合唯一。"""
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=50)
    description: str | None = Field(default=None, max_length=255)
    template: str = Field(min_length=1, max_length=20_000)
    is_active: bool = True


class PromptTemplateUpdate(BaseModel):
    """更新模板入参，name/version 作为调用标识不可修改。"""
    model_config = ConfigDict(extra="forbid")

    description: str | None = Field(default=None, max_length=255)
    template: str | None = Field(default=None, min_length=1, max_length=20_000)
    is_active: bool | None = None


class PromptTemplateOut(BaseModel):
    """模板详情出参。"""
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    version: str
    description: str | None
    template: str
    is_active: bool
    created_at: datetime
    updated_at: datetime


class PromptRenderRequest(BaseModel):
    """按名称 + 版本渲染模板。"""
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=50)
    variables: dict[str, str] = Field(default_factory=dict)


class PromptRenderResponse(BaseModel):
    """渲染结果与本次用到的变量。"""
    content: str
    variables_used: list[str] = Field(default_factory=list)
