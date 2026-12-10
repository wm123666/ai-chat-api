-- 创建表
CREATE TABLE model_configs (
  id VARCHAR(36) PRIMARY KEY,
  model_group VARCHAR(50) NOT NULL,
  model_name VARCHAR(100) NOT NULL,
  provider VARCHAR(50) NOT NULL,
  api_key VARCHAR(255) NOT NULL,
  base_url VARCHAR(255),

  -- 状态与路由控制
  is_primary BOOLEAN NOT NULL DEFAULT FALSE,
  weight INTEGER NOT NULL DEFAULT 100,
  status BOOLEAN NOT NULL DEFAULT TRUE,        -- 人工启停状态
  health_status BOOLEAN NOT NULL DEFAULT TRUE, -- 系统探活状态
  is_deleted BOOLEAN NOT NULL DEFAULT FALSE,   -- 逻辑删除

  -- 扩展与时间
  extra_params JSONB DEFAULT '{}',             -- 使用 JSONB 存储扩展参数
  created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 添加注释 (PostgreSQL 风格)
COMMENT ON TABLE model_configs IS 'LLM网关模型配置表';
COMMENT ON COLUMN model_configs.id IS '主键UUID';
COMMENT ON COLUMN model_configs.model_group IS '逻辑模型组名，如 prod-chat';
COMMENT ON COLUMN model_configs.model_name IS '实际模型名，如 gpt-4o';
COMMENT ON COLUMN model_configs.provider IS '供应商，如 openai, deepseek';
COMMENT ON COLUMN model_configs.api_key IS 'API Key (建议存密文)';
COMMENT ON COLUMN model_configs.is_primary IS '是否为主模型';
COMMENT ON COLUMN model_configs.weight IS '负载均衡权重';
COMMENT ON COLUMN model_configs.status IS '状态: TRUE-启用, FALSE-禁用';
COMMENT ON COLUMN model_configs.health_status IS '健康状态: TRUE-健康, FALSE-异常';
COMMENT ON COLUMN model_configs.is_deleted IS '逻辑删除: TRUE-已删除, FALSE-正常';
COMMENT ON COLUMN model_configs.extra_params IS '扩展参数(JSONB格式)';

-- 创建索引
-- 1. 核心查询索引：按组查主模型 (仅查询未删除的数据)
CREATE INDEX idx_group_primary ON model_configs (model_group, is_primary) WHERE is_deleted = FALSE;

-- 2. 列表查询索引：按组查有效模型列表
CREATE INDEX idx_group_list ON model_configs (model_group, weight DESC) WHERE is_deleted = FALSE;

-- 3. 针对 JSONB 字段的 GIN 索引 (如果需要频繁根据 extra_params 内部字段查询)
-- CREATE INDEX idx_extra_params ON model_configs USING GIN (extra_params);