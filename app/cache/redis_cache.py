import redis
import json

redis_client = redis.Redis(host='localhost', port=6379, db=0, decode_responses=True)
CACHE_KEY_PREFIX = "llm_gateway:models:"

def get_models_from_cache(model_group: str):
    """从缓存获取模型配置"""
    cache_key = f"{CACHE_KEY_PREFIX}{model_group}"
    cached_data = redis_client.get(cache_key)
    if cached_data:
        return json.loads(cached_data)
    return None

def set_models_to_cache(model_group: str, models_data: list):
    """写入缓存，设置 1 小时过期"""
    cache_key = f"{CACHE_KEY_PREFIX}{model_group}"
    redis_client.setex(cache_key, 3600, json.dumps(models_data))

def invalidate_cache(model_group: str):
    """配置变更时主动失效缓存"""
    cache_key = f"{CACHE_KEY_PREFIX}{model_group}"
    redis_client.delete(cache_key)