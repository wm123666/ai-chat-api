-- 模型配置表（PostgreSQL 13+，gen_random_uuid 依赖 PG13+）
-- 与应用 ORM 模型 app/orm/schemas.py::ModelSetting 对齐：表名、列名、类型、可空性保持一致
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
  extra_params JSON NOT NULL DEFAULT '{}',    -- 扩展参数（超时、重试等）
  created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),

  CONSTRAINT ck_model_settings_is_primary CHECK (is_primary IN (0, 1))
);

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
COMMENT ON COLUMN model_settings.extra_params IS '扩展参数(JSON格式，如超时、重试次数)';
COMMENT ON COLUMN model_settings.created_at IS '创建时间(UTC，不带时区)';

-- 创建索引
-- 按模型组查询主备模型（与 ORM 的 index=True 对应）
CREATE INDEX IF NOT EXISTS ix_model_settings_model_group ON model_settings (model_group);
