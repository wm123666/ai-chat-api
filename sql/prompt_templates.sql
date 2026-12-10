-- 提示词模板版本表（PostgreSQL 13+，gen_random_uuid 依赖 PG13+）
-- 与应用 ORM 模型 app/orm/schemas.py::PromptTemplate 对齐：
--   时间列统一为不带时区的 TIMESTAMP，存 UTC 值（与 ORM 使用 datetime.utcnow 一致）
--   id / created_at / updated_at 额外提供 server default，便于不经过应用的手工插入
-- 同一 name 下用 version 区分版本，name + version 唯一

CREATE TABLE IF NOT EXISTS prompt_templates (
  id VARCHAR(36) PRIMARY KEY DEFAULT gen_random_uuid(),
  name VARCHAR(100) NOT NULL,                 -- 模板名，如 customer_support
  version VARCHAR(50) NOT NULL,               -- 版本号，如 v1 / v2
  description VARCHAR(255),                   -- 用途说明
  template TEXT NOT NULL,                     -- Jinja2 模板正文，变量写作 {{ 变量名 }}

  -- 状态与时间
  is_active BOOLEAN NOT NULL DEFAULT TRUE,    -- 停用后 chat 与渲染接口不可见
  created_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
  updated_at TIMESTAMP NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),

  -- 版本唯一：同一模板名不允许重复版本
  CONSTRAINT uq_prompt_template_name_version UNIQUE (name, version)
);

-- 添加注释 (PostgreSQL 风格)
COMMENT ON TABLE prompt_templates IS 'LLM网关提示词模板版本表';
COMMENT ON COLUMN prompt_templates.id IS '主键UUID';
COMMENT ON COLUMN prompt_templates.name IS '模板名，业务按 name + version 调用';
COMMENT ON COLUMN prompt_templates.version IS '模板版本号，新建版本而非覆盖旧版';
COMMENT ON COLUMN prompt_templates.description IS '模板用途说明';
COMMENT ON COLUMN prompt_templates.template IS 'Jinja2 模板正文，缺失变量时渲染报错';
COMMENT ON COLUMN prompt_templates.is_active IS '启用状态: TRUE-启用, FALSE-停用';
COMMENT ON COLUMN prompt_templates.created_at IS '创建时间(UTC，不带时区)';
COMMENT ON COLUMN prompt_templates.updated_at IS '更新时间(UTC，不带时区)，由应用更新时写入';

-- 创建索引
-- 按模板名过滤/分组查询（与 ORM 的 index=True 对应）
CREATE INDEX IF NOT EXISTS ix_prompt_templates_name ON prompt_templates (name);

-- 说明：渲染热路径按 name + version 精确查询，已由 uq_prompt_template_name_version 唯一索引覆盖，
-- 无需再为 is_active 单独建部分索引（模板数量少，收益有限）。
