-- 调用审计表：与 app/orm/models.py::CallTraceRecord 对齐
-- 记录每次尝试的模型、模板版本、Token 分类、成本、延迟与错误码，供 /stats/traces 聚合
-- 时间列使用带时区的 TIMESTAMPTZ，与 CallTrace.timestamp（UTC）一致
--
-- Token 与成本列允许为 NULL：NULL 表示上游未报告用量或无法核算成本，
-- 与真实数值 0 区分开；统计接口会对未知值单独计数。

CREATE TABLE IF NOT EXISTS call_traces (
  id BIGSERIAL PRIMARY KEY,
  request_id VARCHAR(64) NOT NULL,
  timestamp TIMESTAMPTZ NOT NULL,
  requested_model VARCHAR(100) NOT NULL,
  actual_model VARCHAR(100),
  prompt_name VARCHAR(100),
  prompt_version VARCHAR(50),
  input_tokens INTEGER,
  output_tokens INTEGER,
  cached_tokens INTEGER,
  reasoning_tokens INTEGER,
  cost_usd DOUBLE PRECISION,
  latency_ms INTEGER NOT NULL DEFAULT 0,
  first_token_ms INTEGER,
  attempts INTEGER NOT NULL DEFAULT 0,
  status VARCHAR(20) NOT NULL,
  error_code VARCHAR(100)
);

-- 兼容已按旧结构建表的实例：补齐新增列并放开 Token/成本的 NOT NULL 约束
ALTER TABLE call_traces ADD COLUMN IF NOT EXISTS cached_tokens INTEGER;
ALTER TABLE call_traces ADD COLUMN IF NOT EXISTS reasoning_tokens INTEGER;
ALTER TABLE call_traces ALTER COLUMN input_tokens DROP NOT NULL;
ALTER TABLE call_traces ALTER COLUMN input_tokens DROP DEFAULT;
ALTER TABLE call_traces ALTER COLUMN output_tokens DROP NOT NULL;
ALTER TABLE call_traces ALTER COLUMN output_tokens DROP DEFAULT;
ALTER TABLE call_traces ALTER COLUMN cost_usd DROP NOT NULL;
ALTER TABLE call_traces ALTER COLUMN cost_usd DROP DEFAULT;

-- 统计接口按时间窗口与 request_id 过滤，补齐对应索引（与 ORM 的 index=True 对齐）
CREATE INDEX IF NOT EXISTS ix_call_traces_request_id ON call_traces (request_id);
CREATE INDEX IF NOT EXISTS ix_call_traces_timestamp ON call_traces (timestamp);

COMMENT ON TABLE call_traces IS 'LLM网关调用审计明细';
COMMENT ON COLUMN call_traces.request_id IS '请求级ID，同一次请求的多次尝试与接口响应、统计查询共用';
COMMENT ON COLUMN call_traces.actual_model IS '实际服务的物理模型名；预处理失败时为 NULL';
COMMENT ON COLUMN call_traces.prompt_name IS '使用的提示词模板名';
COMMENT ON COLUMN call_traces.prompt_version IS '使用的提示词模板版本';
COMMENT ON COLUMN call_traces.input_tokens IS '输入Token总量，包含缓存命中部分；NULL 表示上游未报告';
COMMENT ON COLUMN call_traces.output_tokens IS '输出Token总量，包含推理部分；NULL 表示上游未报告';
COMMENT ON COLUMN call_traces.cached_tokens IS '输入Token中缓存命中的分类用量；NULL 表示未知';
COMMENT ON COLUMN call_traces.reasoning_tokens IS '输出Token中推理分类用量；NULL 表示未知';
COMMENT ON COLUMN call_traces.cost_usd IS '按模型单价核算的调用成本（USD）；用量未知或未调用模型时为 NULL';
COMMENT ON COLUMN call_traces.first_token_ms IS '首个Token耗时（仅流式有值）';
COMMENT ON COLUMN call_traces.status IS 'success / failed';
COMMENT ON COLUMN call_traces.error_code IS '失败错误码；预处理失败同样记录';
