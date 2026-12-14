from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

# 配额统计周期：daily 当日 / monthly 当月 / total 累计（不重置）
QuotaPeriod = Literal["daily", "monthly", "total"]


class ModelSettingBase(BaseModel):
    """模型配置的公共字段。"""
    model_config = ConfigDict(extra="forbid")

    model_group: str = Field(min_length=1, max_length=50)
    model_name: str = Field(min_length=1, max_length=100)
    provider: str = Field(min_length=1, max_length=50)
    api_key: str = Field(min_length=1, max_length=255)
    base_url: str | None = Field(default=None, max_length=255)
    is_primary: int = Field(default=0, ge=0, le=1)
    weight: int = Field(default=100, ge=0)
    extra_params: dict[str, Any] = Field(default_factory=dict)
    token_quota: int | None = Field(
        default=None, ge=0, description="周期内 Token 配额上限（输入+输出），null 表示不限额"
    )
    quota_period: QuotaPeriod = Field(
        default="daily", description="配额统计周期：daily / monthly / total"
    )


class ModelSettingCreate(ModelSettingBase):
    """新增模型配置入参。"""


class ModelSettingUpdate(BaseModel):
    """局部更新入参，未提供的字段保持不变。"""
    model_config = ConfigDict(extra="forbid")

    model_name: str | None = Field(default=None, min_length=1, max_length=100)
    provider: str | None = Field(default=None, min_length=1, max_length=50)
    api_key: str | None = Field(default=None, min_length=1, max_length=255)
    base_url: str | None = Field(default=None, max_length=255)
    is_primary: int | None = Field(default=None, ge=0, le=1)
    weight: int | None = Field(default=None, ge=0)
    extra_params: dict[str, Any] | None = None
    token_quota: int | None = Field(default=None, ge=0)
    quota_period: QuotaPeriod | None = None


class ModelSettingOut(ModelSettingBase):
    """模型配置出参。"""
    model_config = ConfigDict(from_attributes=True)

    id: str
    created_at: datetime


class ModelSettingSummary(BaseModel):
    """列表出参：不下发 api_key，避免密钥随列表扩散。"""
    model_config = ConfigDict(from_attributes=True)

    id: str
    model_group: str
    model_name: str
    provider: str
    base_url: str | None = None
    is_primary: int
    weight: int
    extra_params: dict[str, Any] = Field(default_factory=dict)
    token_quota: int | None = None
    quota_period: QuotaPeriod = "daily"
    created_at: datetime
