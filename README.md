# AI Chat API

基于 FastAPI 的 LLM 网关：对内提供统一的 OpenAI-Compatible 调用入口，对外屏蔽供应商差异，并附带模型配置管理、提示词模板版本管理、调用审计与主备模型故障切换。

## 功能特性

| 能力 | 说明 |
|------|------|
| 统一对话入口 | `POST /chat/v1/llm` 一次返回完整结果；流式请走 `POST /chat/v1/llm/stream` |
| 供应商适配 | 适配器注册表按 `provider` 取实现，OpenAI 兼容与 Azure OpenAI 分别由独立适配器承接 |
| 动态路由 | 按请求 `model` 匹配 `model_group`，无匹配时返回 404 `MODEL_NOT_FOUND` |
| 主备模型切换 | 单模型 3 次指数退避重试（0.5s / 1s / 2s）后切换备用模型，可重试判定见 `app/core/retry.py` |
| Token 配额 | 每个物理模型可配置周期内 Token 配额（`daily` / `monthly` / `total`），发起上游调用前按 `call_traces` 累计用量校验；超额候选被跳过，全部耗尽返回 429 `TOKEN_QUOTA_EXCEEDED` |
| 提示词模板 | 模板存于 PostgreSQL，Jinja2 渲染；提供可视化管理页面与 JSON API，按 `name + version` 调用 |
| 模型配置管理 | 模型组内主备切换、权重排序，读取链路带 Redis 缓存 |
| 结构化输出 | 支持 `json_schema` 与 `json_object` 两种约束模式 |
| 调用审计 | 记录请求标识、模型、模板版本、Token 分类（含 cached / reasoning）、成本、延迟、尝试次数与状态，best-effort 落库 `call_traces`；预处理失败同样入账 |
| 可观测性 | 请求级 `X-Request-Id` 贯通响应、审计账本与统计查询，耗时日志、`/health` 系列探针、`GET /stats/traces` 聚合 |

## 技术栈

- Python 3.12 + FastAPI 0.165 + Starlette
- SQLAlchemy 2.1 + PostgreSQL 16（驱动 `psycopg` 3）
- Jinja2 3.1（模板渲染 + 管理页面）
- jsonschema 4.26（结构化输出校验）
- pydantic 2 / pydantic-settings
- structlog（开发环境彩色控制台、生产环境 JSON）
- Redis 6（模型配置缓存，不可用时自动降级为直连数据库）
- pytest + httpx（集成测试）

## 目录结构

```
ai-chat-api/
├── app/
│   ├── main.py                     # FastAPI 入口：中间件、路由挂载、全局异常处理
│   ├── config/                     # 配置包
│   │   ├── __init__.py             # pydantic-settings 配置，读取 .env
│   │   └── pricing.py              # 模型单价表（调用成本核算）
│   ├── cache/redis_cache.py        # 模型配置缓存（1 小时 TTL，Redis 不可用自动降级）
│   ├── core/
│   │   ├── errors.py               # GatewayError：稳定错误码 + HTTP 状态
│   │   ├── logging_config.py       # structlog 配置
│   │   ├── rate_limiter.py         # 单模型限流（TPM / TPS / 并发）
│   │   └── retry.py                # is_retryable + 指数退避（3 次 / 0.5s·1s·2s）
│   ├── models/                     # Pydantic 请求/响应契约
│   │   ├── message.py              # Message、PromptSelection
│   │   ├── request.py              # LLMRequest（字段白名单校验）
│   │   ├── response.py             # LLMResponse
│   │   ├── model_config.py         # ModelConfig：模型能力声明
│   │   ├── model_target.py         # ModelTarget：传输层模型与鉴权快照
│   │   ├── model_setting.py        # 模型配置出入参
│   │   ├── prompt.py               # 提示词模板出入参
│   │   ├── health.py               # HealthResponse
│   │   ├── trace.py                # CallTrace
│   │   └── usage.py                # Usage
│   ├── orm/
│   │   ├── database.py             # 连接串、引擎、会话工厂、get_db 依赖
│   │   └── models.py               # SQLAlchemy 模型定义
│   ├── providers/
│   │   ├── __init__.py             # 适配器注册表：按 provider 名称取实现
│   │   ├── protocol.py             # Provider / ResponsesCapable 协议
│   │   ├── gateway.py              # 编排层：动态路由 + 重试 + 限流 + 审计
│   │   ├── openai_compatible.py    # OpenAI 兼容协议传输适配器
│   │   └── azure_openai.py         # Azure OpenAI 鉴权适配器
│   ├── routers/
│   │   ├── chat.py                 # 对话与 SSE 流式对话
│   │   ├── health.py               # 健康检查
│   │   ├── model_settings.py       # 模型配置 CRUD / 主备切换
│   │   ├── prompts_pages.py        # 提示词模板后台页面（SSR）
│   │   ├── prompts_api.py          # 提示词模板 JSON API
│   │   └── stats.py                # GET /stats/traces 调用审计聚合
│   ├── services/
│   │   ├── prompt_service.py       # 模板读取、Jinja2 渲染、上下文注入
│   │   └── trace_service.py        # 调用审计、成本计算与落库
│   └── templates/                  # Jinja2 管理页面
├── sql/
│   ├── model_settings.sql                  # model_settings 建表（与 ORM 对齐）
│   ├── prompt_templates.sql        # 提示词模板建表
│   ├── call_traces.sql             # 调用审计建表
│   └── seed_model_settings.sql     # 主备模型种子数据
├── scripts/
│   └── verify_all.sh               # 六大功能冒烟验证脚本
├── tests/                          # pytest 集成测试（依赖 PostgreSQL）
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── .env.example
```

## 快速开始

### 1. 前置条件

- Python 3.12+
- PostgreSQL 13+（`sql/prompt_templates.sql` 使用 `gen_random_uuid()`）
- Redis（仅模型配置查询接口使用；不启动会在该接口报连接错误）

### 2. 配置环境变量

```bash
cp .env.example .env
```

按实际情况修改 `.env`：

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `ENVIRONMENT` | `development` | `development` 开启 `/docs` 与彩色日志 |
| `LOG_LEVEL` | `INFO` | 日志级别 |
| `DATABASE_URL` | 空 | 完整连接串，优先级最高 |
| `POSTGRES_HOST` / `PORT` | `127.0.0.1` / `5432` | 未配置 `DATABASE_URL` 时用于拼接连接串 |
| `POSTGRES_USER` / `PASSWORD` | `postgres` / 空 | 数据库账号 |
| `POSTGRES_DB` | `gateway` | 数据库名 |
| `REDIS_URL` | `redis://localhost:6379/0` | 模型配置缓存地址，Redis 不可用时自动降级 |

`.env` 已在 `.gitignore` 中，请勿提交。

### 3. 安装依赖

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

### 4. 初始化数据库

表结构由人工执行 DDL 初始化，程序不再自动建表（默认假定表已存在）：

```bash
psql -h 127.0.0.1 -U postgres -d gateway -f sql/model_settings.sql
psql -h 127.0.0.1 -U postgres -d gateway -f sql/prompt_templates.sql
psql -h 127.0.0.1 -U postgres -d gateway -f sql/call_traces.sql
```

随后写入主备模型配置（必须修改脚本里的 `api_key` / `base_url` 为真实值）：

```bash
psql -h 127.0.0.1 -U postgres -d gateway -f sql/seed_model_settings.sql
```

也可以通过 `POST /models/create` 接口录入，效果等价。

### 5. 启动服务

```bash
uvicorn app.main:app --reload --host 0.0.0.0 --port 8000
```

开发环境下访问 `http://127.0.0.1:8000/docs` 查看交互式文档，`http://127.0.0.1:8000/prompts` 进入提示词模板管理页面。

### Docker

```bash
docker compose up -d --build
```

镜像内通过 `env_file: .env` 读取配置，服务暴露 `8088 -> 8000`。`docker-compose.yml` 未内置数据库，PostgreSQL 需另行提供并在 `.env` 中指向它。

### 运行测试

```bash
pytest -q
```

测试为集成测试，直接访问本机 PostgreSQL（连接参数来自 `.env`）；数据库未启动时整个用例集自动跳过而不是报错。覆盖健康检查、对话契约（供应商调用被替换为假实现，不触网）、动态路由与重试、提示词模板生命周期与模型配置 CRUD。

### 冒烟验证脚本

服务启动后执行，覆盖健康检查、普通对话、SSE 流式、结构化输出（`response_format`）、提示词模板与审计聚合六项功能：

```bash
./scripts/verify_all.sh
```

可通过 `BASE_URL`、`MODEL`、`PROMPT_NAME`、`PROMPT_VERSION` 环境变量指定目标服务与模型；对话类检查需要真实的供应商 API Key 配置。

## curl 示例

以下命令假定服务运行在 `http://127.0.0.1:8000`，先导出地址变量：

```bash
BASE=http://127.0.0.1:8000
```

### 健康检查

```bash
curl -sS "$BASE/health"          # 汇总状态：healthy / degraded
curl -sS "$BASE/health/live"     # 存活探针
curl -sS "$BASE/health/ready"    # 就绪探针：无可用模型时返回 not_ready
```

### 非流式对话

```bash
curl -sS -X POST "$BASE/chat/v1/llm" \
  -H 'Content-Type: application/json' \
  -H 'X-Request-Id: demo-0001' \
  -d '{
    "model": "prod-chat",
    "messages": [
      {"role": "system", "content": "你是 Python 助手"},
      {"role": "user", "content": "写一个快排"}
    ],
    "timeout_seconds": 30
  }'
```

`X-Request-Id` 可选：不传时服务端生成，传入则原样沿用到响应头、响应体 `request_id` 与 `call_traces`；上限 64 字符，超出截断。`model` 必须是 `model_settings.model_group` 中已存在的组名，否则返回 404 `MODEL_NOT_FOUND`。

### 流式对话（SSE）

```bash
curl -sSN -X POST "$BASE/chat/v1/llm/stream" \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "prod-chat",
    "messages": [{"role": "user", "content": "数到三"}]
  }'
```

`-N` 关闭 curl 的输出缓冲，否则增量帧会被攒块后才打印。流到 `data: [DONE]` 才代表内容完整；若收到带 `terminal` 的错误帧则说明本次输出不完整。

### 结构化输出

```bash
curl -sS -X POST "$BASE/chat/v1/llm" \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "prod-chat",
    "messages": [{"role": "user", "content": "返回 JSON：{\"answer\": \"ok\"}"}],
    "response_format": {
      "type": "json_schema",
      "json_schema": {
        "name": "agent_response",
        "strict": true,
        "schema": {
          "type": "object",
          "properties": {"answer": {"type": "string"}},
          "required": ["answer"],
          "additionalProperties": false
        }
      }
    }
  }'
```

响应中的 `content` 是原始 JSON 文本，`parsed` 是网关解析后的对象；只要求合法 JSON 时把 `response_format` 换成 `{"type": "json_object"}` 即可。

### 带提示词模板的对话

```bash
curl -sS -X POST "$BASE/chat/v1/llm" \
  -H 'Content-Type: application/json' \
  -d '{
    "model": "prod-chat",
    "messages": [{"role": "user", "content": "怎么退货"}],
    "prompt": {
      "name": "customer_support",
      "version": "v1",
      "variables": {"company": "Acme", "tone": "友好", "question": "怎么退货"}
    }
  }'
```

模板需先通过 `POST /api/prompts` 或管理页面创建并处于启用状态，否则返回 400 `unknown_prompt_template`。

### 模型配置管理

```bash
# 新增：provider 须为已注册适配器（openai / deepseek / openai-compatible / azure-openai）
curl -sS -X POST "$BASE/models/create" \
  -H 'Content-Type: application/json' \
  -d '{
    "model_group": "prod-chat",
    "model_name": "deepseek-chat",
    "provider": "deepseek",
    "api_key": "sk-xxx",
    "base_url": "https://api.deepseek.com/v1",
    "is_primary": 1,
    "weight": 100,
    "token_quota": 5000000,
    "quota_period": "daily",
    "extra_params": {"protocol": "chat", "tpm": 200000, "tps": 10, "max_concurrency": 5}
  }'

# 查询组内模型（Redis 缓存优先，响应不含 api_key）
curl -sS "$BASE/models/query/prod-chat"

# 局部更新（只传要改的字段）
curl -sS -X PUT "$BASE/models/models/<model_id>" \
  -H 'Content-Type: application/json' \
  -d '{"weight": 50}'

# 提升为组内主模型（原主模型自动降级）
curl -sS -X POST "$BASE/models/models/<model_id>/promote"

# 删除：成功返回 204 无响应体
curl -sS -o /dev/null -w '%{http_code}\n' -X DELETE "$BASE/models/models/<model_id>"
```

### 提示词模板 API

```bash
# 新建（成功返回 201；name + version 重复返回 409）
curl -sS -X POST "$BASE/api/prompts" \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "customer_support",
    "version": "v1",
    "description": "客服话术模板",
    "template": "你是 {{ company }} 的客服助手，请用 {{ tone }} 的语气回答：{{ question }}",
    "is_active": true
  }'

# 列表（可按名称过滤）
curl -sS "$BASE/api/prompts?name=customer_support"

# 渲染预览：只返回渲染结果，不触达上游模型
curl -sS -X POST "$BASE/api/prompts/render" \
  -H 'Content-Type: application/json' \
  -d '{
    "name": "customer_support",
    "version": "v1",
    "variables": {"company": "Acme", "tone": "友好", "question": "怎么退货"}
  }'

# 更新 / 删除（更新可改正文、描述与启停；name / version 不可改）
curl -sS -X PUT "$BASE/api/prompts/<template_id>" \
  -H 'Content-Type: application/json' \
  -d '{"is_active": false}'
curl -sS -o /dev/null -w '%{http_code}\n' -X DELETE "$BASE/api/prompts/<template_id>"
```

### 调用审计统计

```bash
# 最近 24 小时聚合
curl -sS "$BASE/stats/traces?hours=24"

# 按单次请求过滤：request_id 取自对话响应体或响应头 X-Request-Id
curl -sS "$BASE/stats/traces?hours=1&request_id=<request_id>"
```

`hours` 取值范围 1~720；统计只聚合已落库的 `call_traces` 记录，审计表不可写时对话仍正常返回。

## API 说明

### 对话

`POST /chat/v1/llm`

```json
{
  "model": "prod-chat",
  "messages": [
    {"role": "system", "content": "你是 Python 助手"},
    {"role": "user", "content": "写一个快排"}
  ],
  "timeout_seconds": 30
}
```

请求体字段白名单（`extra="forbid"`，传入未声明字段会返回 422）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `model` | string | 目标模型组：匹配 `model_settings.model_group`（如 `prod-chat`） |
| `messages` | array | 1~100 条，`role` 取 `system` / `user` / `assistant` |
| `stream` | bool | 为 `true` 时同接口直接返回 SSE 流 |
| `response_format` | object | 输出格式（OpenAI 兼容）：`text` / `json_object` / `json_schema` |
| `timeout_seconds` | float | 默认 30，范围 (0, 120] |
| `prompt` | object | 提示词模板选择，见下文 |

`model` 的解析规则：

1. `model` 即逻辑模型组名，按 `model_group` 精确匹配，取该组内全部模型（主模型优先、权重降序）；
2. 优先调用组内主模型（`is_primary=1`），主模型重试耗尽后依次切换组内备用模型；
3. 组名不存在时直接返回 404 `MODEL_NOT_FOUND`（模型不存在），不再回退全局主备模型。

响应体中 `model` 为实际服务的模型（发生切换时即为备用模型）。

响应体中的 `request_id` 与响应头 `X-Request-Id`、审计账本 `call_traces.request_id`、`GET /stats/traces?request_id=` 完全一致，可用于交叉核对一次调用的响应用量与账本记录。

`usage` 保留上游的 Token 分类：

| 字段 | 说明 |
|------|------|
| `input_tokens` / `output_tokens` | 输入 / 输出 Token 总量 |
| `cached_tokens` | 输入中缓存命中的部分（包含在 `input_tokens` 内） |
| `reasoning_tokens` | 输出中的推理 Token（包含在 `output_tokens` 内） |

上游未报告用量时对应字段为 `null`（未知），与真实数值 `0` 区分。流式接口的终态错误帧同样携带 `request_id`，成功流可通过响应头 `X-Request-Id` 与账本关联。

### 流式对话

`POST /chat/v1/llm/stream` 返回 `text/event-stream`。`POST /chat/v1/llm` 只做一次性返回，请求体带 `"stream": true` 会返回 `400 stream_not_supported`，并提示改用流式接口。

严格按 SSE 帧输出：

```text
data: {"token": "你"}

data: {"token": "好"}

data: [DONE]
```

- 每个 `data:` 行后跟空行，JSON 为 UTF-8 原文（`ensure_ascii=False`）；
- 正常结束以 `data: [DONE]` 收尾，客户端**只有收到 `[DONE]` 才代表内容完整**；
- 异常中断不输出 `[DONE]`，而是输出一帧带 `terminal` 字段的终态错误，按上游 `finish_reason` 与断流时机区分：
  - `failed`：首个 token 之前就失败；或上游以 `finish_reason=content_filter` / `failed` / 不支持的结束原因（如 `tool_calls`）收尾；
  - `truncated`：已输出部分 token 后上游断流；或上游 `finish_reason=length`（达到长度上限导致内容不完整）；
  - `unknown`：未归类的异常，`error` 固定为 `stream_unknown_error`，服务端记录异常堆栈；
- 由 `finish_reason` 归因的终态会把原始值透传到 `finish_reason` 字段，终态错误帧示例：`data: {"error": "OUTPUT_TRUNCATED", "message": "输出达到长度上限被截断（finish_reason=length）", "terminal": "truncated", "finish_reason": "length"}`。HTTP 状态码已固定为 200，客户端需按帧判断；
- 客户端主动断开时连接已关闭，不会收到终态帧；服务端仅记录日志并立即关闭上游迭代器，归还限流名额。

### 上游协议选择

对外只有一套输入输出（上述请求体与响应结构），OpenAI Chat Completions / Responses 两种上游协议的差异完全封装在网关内部，调用方无需也不应感知。协议按候选模型配置选择：

```json
{"protocol": "responses"}
```

- 在 `model_settings.extra_params` 中声明 `protocol`，取值 `chat`（默认，Chat Completions）或 `responses`；
- 网关按候选链路逐个模型选择协议，同一请求主模型走 Responses、备用模型走 Chat 也可正常工作；
- 声明 `responses` 但适配器未实现 `ResponsesCapable` 时，该候选被跳过，由下一个候选兜底；
- 两种协议共享主备切换、三维限流、指数退避重试、审计与模板注入逻辑。

### 结构化输出

通过 `response_format` 声明输出格式，语义与 OpenAI 对齐：

```json
{
  "model": "prod-chat",
  "messages": [{"role": "user", "content": "返回一个答案"}],
  "response_format": {
    "type": "json_schema",
    "json_schema": {
      "name": "agent_response",
      "strict": true,
      "schema": {
        "type": "object",
        "properties": {"answer": {"type": "string"}},
        "required": ["answer"],
        "additionalProperties": false
      }
    }
  }
}
```

`response_format.type` 的取值：

- `json_schema`：必须带 `json_schema`（含 `schema`，可选 `name` / `strict`），上游使用严格模式，返回内容按该 Schema 校验；
- `json_object`：只要求返回合法 JSON 对象，不做 Schema 校验；
- `text`：不约束输出格式，等价于不传。

`stream` 与结构化输出（`response_format` 的 `json_object` / `json_schema`）不能同时使用：`/chat/v1/llm` 返回 400 `stream_not_supported`，`/chat/v1/llm/stream` 返回 400 `structured_output_not_supported`。

### 提示词模板调用

```json
{
  "model": "prod-chat",
  "messages": [{"role": "user", "content": "怎么退货"}],
  "prompt": {
    "name": "customer_support",
    "version": "v1",
    "variables": {"company": "Acme", "tone": "友好", "question": "怎么退货"}
  }
}
```

网关按 `name + version` 从数据库取出启用的模板，用 Jinja2 渲染后作为 system 消息注入到 `messages` 最前面。模板不存在、已停用或缺少变量都会返回 400。

### 模型配置管理

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/models/create` | 新增模型配置；设为 Primary 时自动降级同组原主模型 |
| GET | `/models/query/{model_group}` | 查询组内模型（Redis 缓存优先） |
| PUT | `/models/models/{model_id}` | 局部更新 |
| DELETE | `/models/models/{model_id}` | 删除 |
| POST | `/models/models/{model_id}/promote` | 提升为组内主模型 |

配置变更会主动失效对应 `model_group` 的缓存。

每个物理模型还可以配置周期内的 Token 配额（独立字段，不在 `extra_params` 里）：

| 字段 | 类型 | 说明 |
|------|------|------|
| `token_quota` | integer / null | 周期内 Token 配额上限（输入 + 输出），`null`（默认）表示不限额 |
| `quota_period` | string | 配额统计周期：`daily` 当日（默认）/ `monthly` 当月 / `total` 累计不重置 |

配额在**发起上游调用前**校验，用量取自 `call_traces.actual_model` 在统计窗口内的 `input_tokens + output_tokens` 汇总（含重试的每次尝试）。单个候选超额时被跳过，由组内备用模型接管；全部候选都超额时不发起任何上游请求，直接返回 429 `TOKEN_QUOTA_EXCEEDED`，并以同错误码、`attempts=0` 写入审计账本。

`extra_params` 可配置单模型限流配额（三个维度都可省略，省略即不限制）：

```json
{"tpm": 200000, "tps": 10, "max_concurrency": 5}
```

其它可选字段：

| 字段 | 说明 |
|------|------|
| `supports_structured_output` | 覆盖该模型是否支持结构化输出，默认继承请求级配置 |
| `default_headers` | 附加到上游请求的自定义请求头（适配第三方网关鉴权） |
| `api_version` | Azure OpenAI 必填的 API 版本 |

`provider` 必须是已注册的适配器名称（忽略大小写与首尾空格），未注册会在创建/更新模型配置时直接返回 400。

### 提示词模板管理

管理页面：

| 页面 | 说明 |
|------|------|
| `GET /prompts` | 模板列表，展示变量、启用状态与更新时间 |
| `GET /prompts/new` | 新建表单 |
| `GET /prompts/{id}/edit` | 编辑表单（`name`/`version` 只读） |
| `GET·POST /prompts/{id}/preview` | 按变量渲染预览 |

JSON API：

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/prompts?name=` | 列表，可按名称过滤 |
| POST | `/api/prompts` | 新建，`name + version` 重复返回 409 |
| GET | `/api/prompts/{id}` | 详情 |
| PUT | `/api/prompts/{id}` | 更新正文 / 描述 / 启停 |
| DELETE | `/api/prompts/{id}` | 删除 |
| POST | `/api/prompts/render` | 按 `name + version + variables` 渲染，返回内容与变量清单 |

### 健康检查

| 路径 | 用途 |
|------|------|
| `GET /health` | 汇总状态：有可用模型为 `healthy`，否则 `degraded` |
| `GET /health/live` | 存活探针 |
| `GET /health/ready` | 就绪探针，无可用模型时返回 `not_ready` |

### 调用审计统计

`GET /stats/traces?hours=24`

按时间窗口读取落库的 `call_traces`，返回总量以及按模型、按提示词模板两个维度的聚合：

```json
{
  "window_hours": 24,
  "request_id": null,
  "total": {
    "calls": 12,
    "input_tokens": 3200,
    "output_tokens": 1800,
    "cached_tokens": 800,
    "reasoning_tokens": 200,
    "unknown_usage_calls": 0,
    "cost_usd": 0.0032,
    "unknown_cost_calls": 0,
    "avg_latency_ms": 820.5,
    "avg_first_token_ms": 240.0,
    "error_codes": {"RATE_LIMITED": 1}
  },
  "by_model": {"deepseek-chat": {"...": "同上结构"}},
  "by_prompt": {"customer_support@v1": {"...": "同上结构"}}
}
```

模板维度以 `name@version` 为键，未使用模板的调用归入 `no_prompt`；`avg_first_token_ms` 仅统计有首 token 记录的流式调用。

- 支持 `?request_id=` 按单次请求过滤，响应中的 `request_id` 会回显该值，便于与接口响应、账本明细交叉核对；
- Token 与成本只对已知值求和；窗口内记录全部未知时返回 `null` 而不是 0，`unknown_usage_calls` / `unknown_cost_calls` 给出未知条数；
- `cached_tokens` / `reasoning_tokens` 分别是输入、输出的子集，不重复计入总量。

## 提示词模板

模板正文使用 Jinja2 语法，变量写作 `{{ 变量名 }}`：

```jinja2
你是 {{ company }} 的客服助手，请用 {{ tone }} 的语气回答用户问题：
{{ question }}
```

约定：

- `name + version` 唯一；迭代请新建版本，而不是覆盖线上版本
- 只有 `is_active = true` 的模板能被对话接口与渲染接口使用
- 使用 `StrictUndefined`，缺少变量直接报错而非渲染为空串
- 渲染运行在 `SandboxedEnvironment` 中，降低模板注入风险；管理页面输出默认 HTML 转义
- 保存前会解析模板 AST 校验语法，非法模板不入库

数据表定义见 [sql/prompt_templates.sql](sql/prompt_templates.sql)。

## 设计要点

### 单模型限流

每个模型按 `extra_params` 中的 `tpm` / `tps` / `max_concurrency` 三维度独立限流：

- `max_concurrency`：在途请求数上限
- `tps`：1 秒滑动窗口内的请求数
- `tpm`：60 秒滑动窗口内的 Token 消耗，按调用完成后的实际用量登记

配额获取是非阻塞的：任一维度触顶就跳过该模型，由候选链上的下一个模型顶上；全部候选都被限流时返回 `429 RATE_LIMITED`，并写入同错误码的审计记录。流式请求占用并发名额直到流结束（含客户端提前断开）。

### Token 配额

限流约束的是速率，配额约束的是周期内的总量，两者互补且各自独立：

- 配置在 `model_settings.token_quota` / `quota_period`，按物理模型计量，统计窗口由周期决定；
- 检查发生在路由层的请求入口（`app/routers/chat.py`），早于模板渲染与上游调用：先解析组内候选链，剔除已超额模型，再把剩余候选直接传给网关，避免网关重复解析；
- 用量只累计审计账本中可见的 Token，因此审计落库失败的那次消耗不会被计入（查询失败按 0 处理并告警，不阻断调用），配额属于软约束；
- 同一个 `model_name` 若出现在多个模型组，共用同一份用量统计。

### 动态路由与重试

`LLMGateway` 按请求 `model`（即 `model_group`）解析组内候选链路（主模型优先、权重降序；组名不存在时返回 404 `MODEL_NOT_FOUND` 并落审计 `error_code=MODEL_NOT_FOUND`），再按每个候选的 `provider` 从注册表选择适配器，逐个模型尝试：

- 单模型最多 3 次，可重试错误按 0.5s / 1s / 2s 指数退避；耗尽后才切换下一个候选模型
- 仅当 `is_retryable(exc)` 为真（连接失败、超时、限流、`TimeoutError`、`ConnectionError`）才重试
- 认证类等不可重试错误直接抛出，避免掩盖配置问题
- SDK 客户端固定 `max_retries=0`，防止 SDK 内部重试与网关重试叠加
- 流式场景只在**首个 token 吐出之前**允许重试，已输出内容后断流不再重试，避免向客户端重复推送
- 单个候选的适配器未注册或异常时跳过该候选，继续尝试后续模型
- 全部候选都只被限流跳过（未发生真实调用）时返回 `429 RATE_LIMITED`；若发生过真实失败，则抛出最后一次的真实异常
- 每个候选的结构化输出能力可由 `extra_params` 覆盖请求级配置；未声明支持却被要求结构化输出时返回 `400 STRUCTURED_OUTPUT_UNSUPPORTED`
- 上游协议同样由候选 `extra_params.protocol` 决定（`chat` 默认 / `responses`），对外仅暴露统一的 `complete` / `stream` 入口

### 供应商适配器

适配器只负责单次传输：鉴权、请求体翻译与响应结构校验都在适配器内完成，路由、限流、重试、审计由 `LLMGateway` 统一编排。

| provider | 适配器 | 说明 |
|----------|--------|------|
| `openai` / `deepseek` / `openai-compatible` | `OpenAICompatibleProvider` | Bearer API Key + 自定义 `base_url` |
| `azure-openai` | `AzureOpenAIProvider` | `base_url` 为 Azure 端点，`extra_params.api_version` 必填，使用 `api-key` 鉴权 |

接入新协议时：实现 `Provider` 的非流式/流式方法（需要 Responses API 时再实现 `ResponsesCapable`），调用 `register_provider(name, adapter)` 注册即可，网关与路由层无需改动。

### Responses API 支持

`OpenAICompatibleProvider` 同时实现 Chat Completions 与 Responses 两种协议：Responses 请求使用 `input` 字段，结构化输出通过 `text.format` 约束，流式增量来自 `response.output_text.delta` 事件，用量取事件中的 `input_tokens` / `output_tokens`。两种协议对外共用 `/chat/v1/llm` 与 `/chat/v1/llm/stream`，由网关按模型配置 `extra_params.protocol` 在内部选择并分发。

### 调用审计

`record_trace` 记录 `request_id`、请求模型、实际模型、模板名与版本、Token 用量（含 `cached_tokens` / `reasoning_tokens` 分类）、成本（`calculate_cost` 按实际模型单价计算）、总延迟、首 token 耗时（仅流式，未产出 token 时为 `null`）、尝试次数、状态与错误码，以 `llm_call_trace=` 前缀写结构化日志，并 best-effort 写入 `call_traces` 表。落库失败只告警，不影响主调用链；进程内仍保留 `CALL_TRACES` 供测试与调试。

- `request_id` 由 HTTP 中间件生成（或沿用调用方 `X-Request-Id`），路由透传给网关，响应、账本与统计查询共用同一个值；
- 上游未报告用量时 Token 写 `NULL` 而不是 0，成本随之写 `NULL`，避免把缺失数据误记为免费调用；
- 未进入上游调用的预处理失败（模板不存在、缺变量、接口组合校验失败等）同样以 `failed` + 明确 `error_code` 落账，`attempts=0`、`actual_model=NULL`。

### 调用成功校验

网关从四个层面判断一次上游调用是否成功，失败时统一转换为 `GatewayError` 并写入审计：

| 层面 | 校验内容 | 错误码 / 处理 |
|------|----------|---------------|
| 连接 | DNS、连接失败、超时、连接中断 | `UPSTREAM_UNREACHABLE` / `UPSTREAM_TIMEOUT`，可重试 |
| HTTP 状态码 | 429、5xx、408 等临时故障 | 触发指数退避重试 |
| | 401 / 403 认证失败 | `AUTH_FAILED`，不重试，直接抛出 |
| | 400 / 413 / 415 / 422（请求侧问题，调用方可修正） | `UPSTREAM_HTTP_ERROR`，保留上游状态码，不重试 |
| | 其它 4xx（如 404，多为网关配置问题） | `UPSTREAM_HTTP_ERROR`，折叠为 502，不重试 |
| 响应结构 | 非流式缺少 `choices` / `message.content`；流式事件缺少 `type`、未收到 `response.completed` 或没有任何增量 | `INVALID_UPSTREAM_RESPONSE` |
| 输出内容 | `response_format.type=json_schema` 时，输出必须是合法 JSON 且通过 JSON Schema 校验 | `INVALID_JSON_OUTPUT` / `SCHEMA_VALIDATION_FAILED` |

连接与状态码判定集中在 `app/core/retry.py`，结构校验与 Schema 校验在 `OpenAICompatibleProvider` 内完成；重试耗尽后抛出最后一次真实异常对应的错误码。

### 错误契约

业务异常统一抛 `GatewayError(code, message, status_code)`，由全局处理器转换为：

```json
{
  "error": "missing_prompt_variable",
  "message": "缺少 Prompt 变量：'tone' is undefined",
  "request_id": "1f0c7a9e8b4d4c0f9a2e6d3b5c7f8a90"
}
```

错误响应同样携带 `request_id`，与响应头 `X-Request-Id`、审计账本中的记录一致；预处理失败也会以该 ID 落账。

#### GatewayError 错误码与消息全集

下表覆盖当前所有 `GatewayError` 抛出点（`{...}` 为动态片段）；调用方应以 `error` 做分支判断，`message` 仅作展示。

| 错误码 | HTTP 状态 | message | 触发场景 |
|--------|-----------|---------|----------|
| `stream_not_supported` | 400 | `该接口不支持流式返回，请改用 POST /chat/v1/llm/stream 接口` | `POST /chat/v1/llm` 携带 `stream=true` |
| `structured_output_not_supported` | 400 | `流式接口不支持结构化输出（response_format），请改用 POST /chat/v1/llm 接口` | 流式接口携带 `response_format` |
| `unknown_prompt_template` | 400 | `Prompt 模板不存在或已停用` | 对话请求引用的模板不存在或已停用 |
| `invalid_prompt_template` | 400 | `模板语法错误：{detail}（第 {line} 行）` | Jinja2 模板语法非法 |
| `missing_prompt_variable` | 400 | `缺少 Prompt 变量：{detail}` | 模板变量缺失（`StrictUndefined`） |
| `STRUCTURED_OUTPUT_UNSUPPORTED` | 400 | `当前模型未声明支持结构化输出` | 要求结构化输出但候选模型未声明该能力 |
| `UPSTREAM_HTTP_ERROR` | 400 / 413 / 415 / 422 | `上游模型拒绝了本次请求（HTTP {status}），请检查请求参数` | 上游判定请求本身非法，调用方可自行修正 |
| `MODEL_NOT_FOUND` | 404 | `模型组 {model} 不存在，请检查 model 参数` | `request.model` 在 `model_settings.model_group` 中无匹配 |
| `PROMPT_NOT_FOUND` | 404 | `Prompt 模板不存在` | 页面 / API 按 ID 读取不存在的模板 |
| `CONTENT_FILTERED` | 422 | `输出被上游安全策略拦截（finish_reason=content_filter）` | 流式输出触发上游内容过滤 |
| `RATE_LIMITED` | 429 | `上游模型限流，请稍后重试` | 上游返回 HTTP 429（单模型 3 次重试耗尽后） |
| `RATE_LIMITED` | 429 | `所有候选模型均已触发限流，请稍后重试` | 全部候选被本地 TPM / TPS / 并发限流跳过 |
| `TOKEN_QUOTA_EXCEEDED` | 429 | `模型组 {model} 的 Token 配额已用尽，请稍后重试或调整配额` | 候选模型的 `token_quota` 周期配额全部耗尽，未发起上游调用 |
| `OPERATION_NOT_SUPPORTED` | 501 | `候选模型均不支持该调用方式` | 全部候选适配器未实现所选协议（如 Responses） |
| `PROVIDER_NOT_SUPPORTED` | 501 | `未注册的供应商适配器：{provider}` | 候选 `provider` 未在适配器注册表登记 |
| `UPSTREAM_TIMEOUT` | 504 | `上游模型调用超时` | 上游超时（`APITimeoutError` / `TimeoutError` / HTTP 408） |
| `UPSTREAM_UNREACHABLE` | 502 | `无法连接上游模型服务` | DNS 失败、连接被拒或连接中断（`APIConnectionError`） |
| `AUTH_FAILED` | 502 | `上游模型认证失败，请检查 API Key` | 上游返回 401 / 403，不重试 |
| `UPSTREAM_5XX` | 502 | `上游模型服务异常` | 上游返回 5xx |
| `UPSTREAM_HTTP_ERROR` | 502 | `上游模型返回 HTTP {status}` | 其它不可重试的 4xx（如 404，多为网关配置问题） |
| `PROVIDER_NOT_CONFIGURED` | 502 | `Azure OpenAI 需要 base_url 与 extra_params.api_version` | Azure 适配器缺少 `base_url` / `api_version` |
| `INVALID_UPSTREAM_RESPONSE` | 502 | `上游响应缺少 choices` / `上游响应缺少 message.content` / `上游 Responses 响应缺少输出文本` / `上游流式事件缺少 type 字段` / `上游流式响应缺少终态事件（response.completed / response.incomplete），可能被中断` / `上游流式响应未返回任何内容` | 非流式、Responses 或流式响应结构校验失败 |
| `INVALID_JSON_OUTPUT` | 502 | `模型输出不是合法 JSON：{detail}` | `json_schema` 模式下输出无法解析为 JSON |
| `SCHEMA_VALIDATION_FAILED` | 502 | `模型输出不符合指定 JSON Schema：{detail}` | 输出 JSON 未通过调用方给出的 Schema |
| `OUTPUT_TRUNCATED` | 502 | `输出达到长度上限被截断（finish_reason=length）` | 流式 `finish_reason=length`（Responses 的 `max_output_tokens` 归一化为 `length`） |
| `UPSTREAM_STREAM_FAILED` | 502 | `上游流式响应以失败状态结束` | `finish_reason=failed`（含 Responses `response.failed` / `error` 事件） |
| `UNSUPPORTED_FINISH_REASON` | 502 | `上游返回工具调用，当前接口不支持（finish_reason=tool_calls）` / `上游返回函数调用，当前接口不支持（finish_reason=function_call）` | 上游以工具 / 函数调用结束 |
| `INCOMPLETE_STREAM` | 502 | `上游流式响应未正常结束（finish_reason={finish_reason}）` | 未识别的 `finish_reason` |

未归类到上述映射的程序异常由全局处理器返回 `500 INTERNAL_ERROR`（`{"error": "INTERNAL_ERROR", "message": "服务器内部错误，请稍后重试"}`），不经过 `GatewayError`。流式接口一旦开始推流，HTTP 状态码固定为 200，上述错误码通过 SSE 终态帧（`error` / `message` / `terminal` / `finish_reason` / `request_id`）下发。


## 注意事项

以下为当前实现的既定约束，部署前需了解：

1. **建表由人工完成**：服务不再执行 `create_all`，启动前需按 `sql/` 下的 DDL 建好 `model_settings`、`prompt_templates` 与 `call_traces`；表不存在时相关接口会直接报错（审计落库失败仅告警）。
2. **模型配置需初始化**：严格路由模式下 `model_settings` 中无匹配记录时对话接口返回 404 `MODEL_NOT_FOUND`，需执行 `sql/seed_model_settings.sql` 或调用 `POST /models/create`。
3. **单价表需维护**：`app/config/pricing.py` 按模型名登记每百万 Token 单价；未登记的模型成本记 0 并输出 `price_missing` 告警日志。
4. **审计落库失败不阻断调用**：`call_traces` 不可写时只输出 `trace_persist_failed` 告警，接口仍正常返回。
5. **SSE 错误帧**：流式开始后 HTTP 状态码已固定，路由层只能通过 `data: {"error": ...}` 帧传递错误，客户端需解析帧内容。
6. **列表接口不返回密钥**：`GET /models/query/{group}` 使用摘要模型，`api_key` 不会出现在响应与 Redis 缓存中。
7. **限流为进程内计数**：限流窗口保存在各进程内存，多 worker 部署时互不可见；需要全局精确限流时，应把窗口计数迁移到 Redis。
8. **未知用量记 NULL**：`call_traces` 的 Token 与成本列允许 `NULL`，表示上游未报告用量或无法核算成本；统计接口只累加已知值并用 `unknown_usage_calls` / `unknown_cost_calls` 提示缺失，不要把 `NULL` 当作 0 消耗。
9. **Token 配额是软约束**：配额用量来自 `call_traces`，审计落库失败或上游未报告用量的调用不计入；单次请求可能小幅越界（与限流同理，准入时无法预知本次消耗）。需要严格硬限额时应在计费侧做二次校验。
