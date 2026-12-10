import uuid
from datetime import datetime
from sqlalchemy import create_engine, Column, String, Boolean, Integer, DateTime, JSON
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import sessionmaker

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
    created_at = Column(DateTime, default=datetime.utcnow)

# 数据库初始化
engine = create_engine("sqlite:///gateway.db") # 生产环境替换为 PostgreSQL/MySQL
Base.metadata.create_all(bind=engine)
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)