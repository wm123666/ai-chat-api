"""数据库基础设施：连接串构建、引擎与会话工厂。

只放基础设施，不放 ORM 模型（模型见 `app/orm/models.py`）。
表结构初始化依赖模型完成注册，因此 `create_all` 在 models.py 末尾执行。
"""

import os
from urllib.parse import quote_plus

from dotenv import load_dotenv
from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base, sessionmaker

# 数据库连接串来自 .env，需在读取环境变量前加载
load_dotenv()

Base = declarative_base()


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

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


def get_db():
    """FastAPI 依赖：每个请求独立会话，请求结束自动关闭。"""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
