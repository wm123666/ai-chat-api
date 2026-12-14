-- 模型配置种子数据
-- 用途：初始化可路由的模型候选（主 + 备）；严格路由模式下未注册的 model 将返回 404 MODEL_NOT_FOUND
-- 使用前请替换 api_key / base_url / model_name 为真实值
-- 脚本可重复执行：组内已存在主模型时不再插入

-- 1. 主模型
INSERT INTO model_settings
  (id, model_group, model_name, provider, api_key, base_url, is_primary, weight, extra_params)
SELECT
  gen_random_uuid(), 'prod-chat', 'deepseek-chat', 'deepseek',
  'REPLACE_WITH_PRIMARY_API_KEY', 'https://api.deepseek.com/v1', 1, 100,
  '{"tpm": 200000, "tps": 10, "max_concurrency": 5}'::json
WHERE NOT EXISTS (
  SELECT 1 FROM model_settings WHERE model_group = 'prod-chat' AND is_primary = 1
);

-- 2. 备用模型（主模型可重试故障时兜底）
INSERT INTO model_settings
  (id, model_group, model_name, provider, api_key, base_url, is_primary, weight, extra_params)
SELECT
  gen_random_uuid(), 'prod-chat', 'gpt-4o-mini', 'openai',
  'REPLACE_WITH_BACKUP_API_KEY', 'https://api.openai.com/v1', 0, 90,
  '{"tpm": 100000, "tps": 5, "max_concurrency": 3}'::json
WHERE NOT EXISTS (
  SELECT 1 FROM model_settings
  WHERE model_group = 'prod-chat' AND model_name = 'gpt-4o-mini'
);
