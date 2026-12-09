ai-chat-api/
├── app/
│   ├── __init__.py
│   ├── main.py              # FastAPI 入口——创建 app、挂载路由、中间件
│   ├── config.py            # 配置管理——pydantic-settings 读取 .env
│   ├── models/
│   │   ├── __init__.py
│   │   └── schemas.py       # Pydantic 请求 / 响应模型
│   ├── routers/
│   │   ├── __init__.py
│   │   ├── chat.py          # /chat 和 /chat/stream 路由
│   │   ├── models.py        # /models 路由——列出可用模型
│   │   └── health.py        # /health 路由
│   ├── services/
│   │   ├── __init__.py
│   │   └── llm_client.py    # LLM 调用客户端——封装多模型调用逻辑
│   └── core/
│       ├── __init__.py
│       └── logging_config.py # structlog 日志配置
├── tests/
│   ├── __init__.py
│   ├── conftest.py           # pytest fixtures
│   ├── test_health.py        # 健康检查测试
│   ├── test_chat.py          # /chat 接口测试
│   └── test_models.py        # /models 接口测试
├── .env.example              # 环境变量模板（提交到 git）
├── .env                      # 实际环境变量（不提交到 git）
├── .gitignore
├── requirements.txt
├── Dockerfile
└── docker-compose.yml
