-- 调用审计表：与 app/orm/models.py::CallTraceRecord 对齐
-- 记录每次尝试的模型、模板版本、Token、成本、延迟与错误码，供 /stats/traces 聚合
-- 时间列使用带时区的 TIMESTAMPTZ，与 CallTrace.timestamp（UTC）一致

CREATE TABLE IF NOT EXISTS call_traces (
  id BIGSERIAL PRIMARY KEY,
  request_id VARCHAR(64) NOT NULL,
  timestamp TIMESTAMPTZ NOT NULL,
  requested_model VARCHAR(100) NOT NULL,
  actual_model VARCHAR(100),
  prompt_name VARCHAR(100),
  prompt_version VARCHAR(50),
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0,
  latency_ms INTEGER NOT NULL DEFAULT 0,
  first_token_ms INTEGER,
  attempts INTEGER NOT NULL DEFAULT 0,
  status VARCHAR(20) NOT NULL,
  error_code VARCHAR(100)
);

COMMENT ON TABLE call_traces IS 'LLM网关调用审计明细';
COMMENT ON COLUMN call_traces.request_id IS '请求级ID，同一次请求的多次尝试共用';
COMMENT ON COLUMN call_traces.actual_model IS '实际服务的物理模型名';
COMMENT ON COLUMN call_traces.prompt_name IS '使用的提示词模板名';
COMMENT ON COLUMN call_traces.prompt_version IS '使用的提示词模板版本';
COMMENT ON COLUMN call_traces.cost_usd IS '按模型单价核算的调用成本（USD）';
COMMENT ON COLUMN call_traces.first_token_ms IS '首个Token耗时（仅流式有值）';
COMMENT ON COLUMN call_traces.status IS 'success / failed';

CREATE INDEX IF NOT EXISTS ix_call_traces_timestamp ON call_traces (timestamp);
CREATE INDEX IF NOT EXISTS ix_call_traces_request_id ON call_traces (request_id);
CREATE INDEX IF NOT EXISTS ix_call_traces_actual_model ON call_traces (actual_model);
