import json
import os

import redis
import structlog
from dotenv import load_dotenv

# 与数据库连接串一样，Redis 地址也来自 .env
load_dotenv()

logger = structlog.get_logger()

REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")
CACHE_KEY_PREFIX = "llm_gateway:models:"

# 连接与读写都设超时，避免 Redis 异常拖慢接口
redis_client = redis.Redis.from_url(
    REDIS_URL,
    decode_responses=True,
    socket_timeout=1.0,
    socket_connect_timeout=1.0,
)


def get_models_from_cache(model_group: str):
    """从缓存获取模型配置；Redis 不可用时降级为未命中。"""
    cache_key = f"{CACHE_KEY_PREFIX}{model_group}"
    try:
        cached_data = redis_client.get(cache_key)
    except redis.RedisError as exc:
        logger.warning("redis.unavailable", op="get", error=str(exc))
        return None
    if cached_data:
        return json.loads(cached_data)
    return None


def set_models_to_cache(model_group: str, models_data: list) -> None:
    """写入缓存，设置 1 小时过期；失败只告警，不影响主流程。"""
    cache_key = f"{CACHE_KEY_PREFIX}{model_group}"
    try:
        redis_client.setex(cache_key, 3600, json.dumps(models_data))
    except redis.RedisError as exc:
        logger.warning("redis.unavailable", op="set", error=str(exc))


def invalidate_cache(model_group: str) -> None:
    """配置变更时主动失效缓存；失败只告警，缓存靠 TTL 自然过期。"""
    cache_key = f"{CACHE_KEY_PREFIX}{model_group}"
    try:
        redis_client.delete(cache_key)
    except redis.RedisError as exc:
        logger.warning("redis.unavailable", op="delete", error=str(exc))
