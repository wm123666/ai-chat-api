# AI Chat API

基于 FastAPI 的 LLM 网关：对内提供统一的 OpenAI-Compatible 调用入口，对外屏蔽供应商差异，并附带模型配置管理、提示词模板版本管理、调用审计与主备模型故障切换。

## 功能特性

| 能力 | 说明 |
|------|------|
| 统一对话入口 | `POST /chat/v1/llm` 一次返回完整结果，`POST /chat/v1/llm/stream` 逐块流式返回 |
| 供应商适配 | `OpenAICompatibleProvider` 隔离协议与认证细节，API Key 只保留在网关内 |
| 主备模型切换 | 主模型触发可重试错误时自动切换备用模型，重试决策复用 `app/core/retry.py` 的 `is_retryable` |
| 提示词模板 | 模板存于 PostgreSQL，Jinja2 渲染；提供可视化管理页面与 JSON API，按 `name + version` 调用 |
| 模型配置管理 | 模型组内主备切换、权重排序，读取链路带 Redis 缓存 |
| 结构化输出 | 支持 `json_schema` 与 `json_object` 两种约束模式 |
| 调用审计 | 记录模型、Token、成本、延迟、尝试次数与状态，输出结构化日志 |
| 可观测性 | 请求级 `X-Request-Id`、耗时日志、`/health` 系列探针 |

## 技术栈

- Python 3.12 + FastAPI 0.165 + Starlette
- SQLAlchemy 2.1 + PostgreSQL 16（驱动 `psycopg` 3）
- Jinja2 3.1（模板渲染 + 管理页面）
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
│   │   └── retry.py                # is_retryable：判断异常是否可重试
│   ├── models/                     # Pydantic 请求/响应契约
│   │   ├── message.py              # Message、PromptSelection
│   │   ├── request.py              # LLMRequest（字段白名单校验）
│   │   ├── response.py             # LLMResponse
│   │   ├── model_config.py         # ModelConfig：模型能力声明
│   │   ├── model_setting.py        # 模型配置出入参
│   │   ├── prompt.py               # 提示词模板出入参
│   │   ├── health.py               # HealthResponse
│   │   ├── trace.py                # CallTrace
│   │   └── usage.py                # Usage
│   ├── orm/
│   │   ├── database.py             # 连接串、引擎、会话工厂、get_db 依赖
│   │   └── models.py               # SQLAlchemy 模型 + 建表
│   ├── providers/
│   │   ├── protocol.py             # Provider 协议
│   │   └── openai_compatible.py    # OpenAI 兼容实现 + 主备重试
│   ├── routers/
│   │   ├── chat.py                 # 对话与流式对话
│   │   ├── health.py               # 健康检查
│   │   ├── model_settings.py       # 模型配置 CRUD / 主备切换
│   │   ├── prompts_pages.py        # 提示词模板后台页面（SSR）
│   │   └── prompts_api.py          # 提示词模板 JSON API
│   ├── services/
│   │   ├── prompt_service.py       # 模板读取、Jinja2 渲染、上下文注入
│   │   └── trace_service.py        # 调用审计与成本计算
│   └── templates/                  # Jinja2 管理页面
├── sql/
│   ├── create.sql                  # model_settings 建表（与 ORM 对齐）
│   ├── prompt_templates.sql        # 提示词模板建表
│   └── seed_model_settings.sql     # 主备模型种子数据
├── tests/                          # pytest 集成测试（依赖 PostgreSQL）
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
├── .env.example
└── readme.txt                      # 早期草稿，已被本文档取代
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

应用导入时会执行 `Base.metadata.create_all` 自动建表；也可以先手工执行 DDL：

```bash
psql -h 127.0.0.1 -U postgres -d gateway -f sql/create.sql
psql -h 127.0.0.1 -U postgres -d gateway -f sql/prompt_templates.sql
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

测试为集成测试，直接访问本机 PostgreSQL（连接参数来自 `.env`）；数据库未启动时整个用例集自动跳过而不是报错。覆盖健康检查、对话契约（供应商调用被替换为假实现，不触网）、提示词模板生命周期与模型配置 CRUD。

## API 说明

### 对话

`POST /chat/v1/llm`

```json
{
  "model": "deepseek",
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
| `model` | string | 调用方指定的模型标识 |
| `messages` | array | 1~100 条，`role` 取 `system` / `user` / `assistant` |
| `stream` | bool | 为 `true` 时必须走 `/chat/v1/llm/stream` |
| `response_schema` | object | JSON Schema，用于结构化输出 |
| `timeout_seconds` | float | 默认 30，范围 (0, 120] |
| `prompt` | object | 提示词模板选择，见下文 |

响应体中 `model` 为实际服务的模型（发生切换时即为备用模型）。

### 流式对话

`POST /chat/v1/llm/stream`，`Content-Type: text/event-stream`，服务端逐块透传上游增量文本。

注意：当前实现直接输出上游文本分片，未封装 `data: {...}` 的 SSE 帧，客户端按原始文本流读取即可。

### Responses API 对话

同一套请求体，底层改走 OpenAI Responses API：

- `POST /chat/v1/responses`：非流式，响应结构与 `/chat/v1/llm` 一致
- `POST /chat/v1/responses/stream`：流式，逐块透传 `response.output_text.delta` 的增量文本

两条路由与 Chat Completions 版本共享主备切换、三维限流、审计与模板注入逻辑。

### 结构化输出

在请求中传 `response_schema`，网关按模型能力选择约束方式：

- `json_schema`：使用 `response_format=json_schema`（严格模式）
- `json_object`：退化为 `json_object`，并把 Schema 说明前置为 system 消息

`stream` 与 `response_schema` 不能同时使用。

### 提示词模板调用

```json
{
  "model": "deepseek",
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

`extra_params` 可配置单模型限流配额（三个维度都可省略，省略即不限制）：

```json
{"tpm": 200000, "tps": 10, "max_concurrency": 5}
```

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

### 主备模型切换

`OpenAICompatibleProvider` 按 `is_primary` 组装候选列表（主 → 备，按 `id` 去重），逐个尝试：

- 仅当 `is_retryable(exc)` 为真（连接失败、超时、限流、`TimeoutError`、`ConnectionError`）且还有候选时才切换
- 认证类等不可重试错误直接抛出，避免掩盖配置问题
- SDK 客户端固定 `max_retries=0`，防止 SDK 内部重试与网关 fallback 叠加
- 流式场景只在**首个 token 吐出之前**允许重试，已输出内容后断流不再重试，避免向客户端重复推送

### Responses API 支持

除 Chat Completions 外，`OpenAICompatibleProvider` 另提供 `complete_responses` / `stream_responses`，走 OpenAI Responses API：请求使用 `input` 字段，结构化输出通过 `text.format` 约束，流式增量来自 `response.output_text.delta` 事件，用量取事件中的 `input_tokens` / `output_tokens`。两者同样具备主备切换、三维限流与调用审计。

### 调用审计

`record_trace` 记录 `request_id`、请求模型、实际模型、模板名与版本、Token 用量、成本（`calculate_cost` 按实际模型单价计算）、总延迟、首 token 耗时（仅流式，未产出 token 时为 `null`）、尝试次数、状态与错误码，同时以 `llm_call_trace=` 前缀写结构化日志。审计数据当前保存在进程内存的 `CALL_TRACES`，重启即清空。

### 错误契约

业务异常统一抛 `GatewayError(code, message, status_code)`，由全局处理器转换为：

```json
{"error": "missing_prompt_variable", "message": "缺少 Prompt 变量：'tone' is undefined"}
```

## 注意事项

以下为当前实现的既定约束，部署前需了解：

1. **启动即建表**：`app/orm/models.py` 在模块导入时执行 `create_all`，数据库不可达会导致进程启动失败。若需延迟初始化，可改为主程序 `startup` 事件中显式调用。
2. **模型配置需初始化**：`model_settings` 为空时对话接口返回 `MODEL_NOT_CONFIGURED`，需执行 `sql/seed_model_settings.sql` 或调用 `POST /models/create`。
3. **单价表需维护**：`app/config/pricing.py` 按模型名登记每百万 Token 单价；未登记的模型成本记 0 并输出 `price_missing` 告警日志。
4. **审计数据在内存**：`CALL_TRACES` 随进程重启清空，长期留存需接入日志采集或落库。
5. **流式接口为原始文本**：`/chat/v1/llm/stream` 直接透传上游增量文本，未封装 `data: {...}` 的 SSE 帧。
6. **列表接口不返回密钥**：`GET /models/query/{group}` 使用摘要模型，`api_key` 不会出现在响应与 Redis 缓存中。
7. **限流为进程内计数**：限流窗口保存在各进程内存，多 worker 部署时互不可见；需要全局精确限流时，应把窗口计数迁移到 Redis。
