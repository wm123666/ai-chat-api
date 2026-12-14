"""应用配置——所有环境相关的变量都在这里"""
from pydantic_settings import BaseSettings
from functools import lru_cache

from app.orm.database import SessionLocal
from app.orm.models import ModelSetting


class Settings(BaseSettings):
    """应用配置类——自动从 .env 文件和系统环境变量读取"""

    # ===== 应用基础 =====
    app_name: str = "AI Chat API"
    app_version: str = "0.1.0"
    environment: str = "development"  # development / production
    log_level: str = "INFO"

    # ===== 服务器 =====
    host: str = "0.0.0.0"
    port: int = 8000

    # ===== 服务限制 =====
    max_tokens_default: int = 4096
    request_timeout: int = 60  # 秒

    model_config = {
        "env_file": ".env",
        "env_file_encoding": "utf-8",
        "case_sensitive": False,
        # .env 中还包含数据库等其他子系统的配置，此处忽略未声明字段
        "extra": "ignore",
    }

    @property
    def is_development(self) -> bool:
        return self.environment == "development"

    @property
    def available_models_from_db(self) -> list[ModelSetting]:
        db = SessionLocal()
        try:
            return db.query(ModelSetting).order_by(
                ModelSetting.is_primary.desc(),
                ModelSetting.weight.desc(),
            ).all()
        finally:
            db.close()

    @property
    def get_primary_model(self) -> ModelSetting:
        db = SessionLocal()
        try:
            return db.query(ModelSetting).filter(ModelSetting.is_primary == 1).first()
        finally:
            db.close()

    @property
    def get_backup_model(self) -> ModelSetting:
        db = SessionLocal()
        try:
            return db.query(ModelSetting).filter(ModelSetting.is_primary == 0).first()
        finally:
            db.close()

    def resolve_candidates(self, requested_model: str) -> list[ModelSetting]:
        """按调用方传入的 model 解析组内候选链路。

        `request.model` 即 `model_settings.model_group`（如 "prod-chat"），严格按组名精确匹配；
        组内按主备与权重排序，主模型优先，失败后依次尝试备用模型。
        组名不存在时返回空列表，由网关编排层报 MODEL_NOT_FOUND。
        """
        db = SessionLocal()
        try:
            return (
                db.query(ModelSetting)
                .filter(ModelSetting.model_group == requested_model)
                .order_by(ModelSetting.is_primary.desc(), ModelSetting.weight.desc())
                .all()
            )
        finally:
            db.close()




# 全局单例——用 lru_cache 保证只初始化一次
@lru_cache()
def get_settings() -> Settings:
    return Settings()