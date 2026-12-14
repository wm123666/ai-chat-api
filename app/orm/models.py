"""SQLAlchemy ORM 模型定义：模型配置与提示词模板。"""

import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    Float,
    Integer,
    String,
    Text,
    UniqueConstraint,
)

from .database import Base


class ModelSetting(Base):
    __tablename__ = "model_settings"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    model_group = Column(String(50), nullable=False, index=True)  # 逻辑模型组名，如 "prod-chat"
    model_name = Column(String(100), nullable=False)              # 实际模型名，如 "gpt-4o"
    provider = Column(String(50), nullable=False)                 # 供应商，如 "openai", "deepseek"
    api_key = Column(String(255), nullable=False)                 # API Key (生产环境应加密)
    base_url = Column(String(255), nullable=True)                 # 自定义 Endpoint
    is_primary = Column(Integer, default=0)                       # 1-主模型, 0-备用模型
    weight = Column(Integer, default=100)                         # 负载均衡权重
    extra_params = Column(JSON, default=dict)                     # 扩展参数（限流配额、超时等）
    token_quota = Column(BigInteger, nullable=True)               # 周期内 Token 配额上限，NULL 表示不限额
    quota_period = Column(String(16), nullable=False, default="daily")  # 配额周期: daily / monthly / total
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class PromptTemplate(Base):
    __tablename__ = "prompt_templates"
    __table_args__ = (
        UniqueConstraint("name", "version", name="uq_prompt_template_name_version"),
    )

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    name = Column(String(100), nullable=False, index=True)        # 模板名，如 "customer_support"
    version = Column(String(50), nullable=False)                  # 版本号，如 "v1"
    description = Column(String(255), nullable=True)              # 用途说明
    template = Column(Text, nullable=False)                       # Jinja2 模板正文
    is_active = Column(Boolean, nullable=False, default=True)     # 是否可被业务调用
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    updated_at = Column(
        DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow
    )


class CallTraceRecord(Base):
    """调用审计落库表，字段与 `app/models/trace.py::CallTrace` 一一对应。"""

    __tablename__ = "call_traces"

    id = Column(Integer, primary_key=True, autoincrement=True)
    request_id = Column(String(64), nullable=False, index=True)
    timestamp = Column(DateTime(timezone=True), nullable=False, index=True)
    requested_model = Column(String(100), nullable=False)
    actual_model = Column(String(100), nullable=True, index=True)
    prompt_name = Column(String(100), nullable=True)
    prompt_version = Column(String(50), nullable=True)
    input_tokens = Column(Integer, nullable=True)       # NULL = 上游未报告
    output_tokens = Column(Integer, nullable=True)      # NULL = 上游未报告
    cached_tokens = Column(Integer, nullable=True)      # 输入中缓存命中部分
    reasoning_tokens = Column(Integer, nullable=True)   # 输出中推理部分
    cost_usd = Column(Float, nullable=True)             # NULL = 无法核算成本
    latency_ms = Column(Integer, nullable=False, default=0)
    first_token_ms = Column(Integer, nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    status = Column(String(20), nullable=False)
    error_code = Column(String(100), nullable=True)
