import os
import uuid
from datetime import datetime
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    DateTime,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
)
from sqlalchemy.orm import declarative_base, sessionmaker

# 数据库连接串来自 .env，需在读取环境变量前加载
load_dotenv()

Base = declarative_base()

class ModelSetting(Base):
    __tablename__ = "model_settings"

    id = Column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    model_group = Column(String(50), nullable=False, index=True)  # 逻辑模型组名，如 "prod-chat"
    model_name = Column(String(100), nullable=False)              # 实际模型名，如 "gpt-4o"
    provider = Column(String(50), nullable=False)                 # 供应商，如 "openai", "deepseek"
    api_key = Column(String(255), nullable=False)                 # API Key (生产环境应加密)
    base_url = Column(String(255), nullable=True)                 # 自定义 Endpoint
    is_primary = Column(Integer, default=0)                   # 是否为主模型
    weight = Column(Integer, default=100)                         # 负载均衡权重
    extra_params = Column(JSON, default=dict)                     # 扩展参数 (如超时、重试次数)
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


def build_database_url() -> str:
    """优先使用完整 DATABASE_URL，否则按 POSTGRES_* 变量拼接外部 PostgreSQL 连接串。"""
    database_url = os.getenv("DATABASE_URL")
    if database_url:
        return database_url
    user = quote_plus(os.getenv("POSTGRES_USER", "postgres"))
    password = quote_plus(os.getenv("POSTGRES_PASSWORD", ""))
    host = os.getenv("POSTGRES_HOST", "127.0.0.1")
    port = os.getenv("POSTGRES_PORT", "5432")
    database = os.getenv("POSTGRES_DB", "gateway")
    return f"postgresql+psycopg://{user}:{password}@{host}:{port}/{database}"


DATABASE_URL = build_database_url()

# 外部数据源：开启连接探活与超时回收，避免网络中断后的失效连接被复用
engine = create_engine(
    DATABASE_URL,
    pool_pre_ping=True,
    pool_recycle=1800,
    pool_size=5,
    max_overflow=10,
    connect_args={"connect_timeout": 10},
)

# 数据库初始化
Base.metadata.create_all(bind=engine)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)