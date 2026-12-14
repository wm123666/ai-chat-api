-- 模型配置表（PostgreSQL 13+，gen_random_uuid 依赖 PG13+）
-- 与应用 ORM 模型 app/orm/models.py::ModelSetting 对齐：表名、列名、类型、可空性保持一致
-- 时间列使用不带时区的 TIMESTAMP 存 UTC，与 ORM 的 datetime.utcnow 一致

CREATE TABLE IF NOT EXISTS model_settings (
  id VARCHAR(36) PRIMARY KEY DEFAULT gen_random_uuid(),
  model_group VARCHAR(50) NOT NULL,           -- 逻辑模型组名，如 prod-chat
  model_name VARCHAR(100) NOT NULL,           -- 实际模型名，如 gpt-4o
  provider VARCHAR(50) NOT NULL,              -- 供应商，如 openai / deepseek
  api_key VARCHAR(255) NOT NULL,              -- API Key（生产环境应加密存储）
  base_url VARCHAR(255),                      -- 自定义 Endpoint
  is_primary INTEGER NOT NULL DEFAULT 0,      -- 1-主模型, 0-备用模型
  weight INTEGER NOT NULL DEFAULT 100,        -- 负载均衡权重
  extra_params JSON NOT NULL DEFAULT '{}',    -- 扩展参数（超时、限流、protocol 协议选择等）
  token_quota BIGINT,                         -- 周期内 Token 配额上限（输入+输出），NULL 表示不限额
  quota_period VARCHAR(16) NOT NULL DEFAULT 'daily',  -- 配额统计周期: daily / monthly / total
  created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),

  CONSTRAINT ck_model_settings_is_primary CHECK (is_primary IN (0, 1)),
  CONSTRAINT ck_model_settings_quota_period CHECK (quota_period IN ('daily', 'monthly', 'total'))
);

-- 已存在的旧表补齐配额列（幂等，可重复执行）
ALTER TABLE model_settings ADD COLUMN IF NOT EXISTS token_quota BIGINT;
ALTER TABLE model_settings ADD COLUMN IF NOT EXISTS quota_period VARCHAR(16) NOT NULL DEFAULT 'daily';

-- 旧表补 CHECK 约束（PostgreSQL 不支持 ADD CONSTRAINT IF NOT EXISTS）
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'ck_model_settings_quota_period'
  ) THEN
    ALTER TABLE model_settings
      ADD CONSTRAINT ck_model_settings_quota_period
      CHECK (quota_period IN ('daily', 'monthly', 'total'));
  END IF;
END
$$;

-- 添加注释 (PostgreSQL 风格)
COMMENT ON TABLE model_settings IS 'LLM网关模型配置表';
COMMENT ON COLUMN model_settings.id IS '主键UUID';
COMMENT ON COLUMN model_settings.model_group IS '逻辑模型组名，如 prod-chat';
COMMENT ON COLUMN model_settings.model_name IS '实际模型名，如 gpt-4o';
COMMENT ON COLUMN model_settings.provider IS '供应商，如 openai, deepseek';
COMMENT ON COLUMN model_settings.api_key IS 'API Key (建议存密文)';
COMMENT ON COLUMN model_settings.base_url IS '自定义 Endpoint，留空使用供应商默认地址';
COMMENT ON COLUMN model_settings.is_primary IS '是否主模型: 1-主模型, 0-备用模型';
COMMENT ON COLUMN model_settings.weight IS '负载均衡权重，越大越优先';
COMMENT ON COLUMN model_settings.extra_params IS '扩展参数(JSON格式，如超时、限流阈值、protocol=chat/responses)';
COMMENT ON COLUMN model_settings.token_quota IS '周期内 Token 配额上限（输入+输出），NULL 表示不限额';
COMMENT ON COLUMN model_settings.quota_period IS '配额统计周期: daily-当日, monthly-当月, total-累计不重置';
COMMENT ON COLUMN model_settings.created_at IS '创建时间(UTC，不带时区)';
