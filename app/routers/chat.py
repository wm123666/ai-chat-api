# app/routers/chat.py
"""聊天相关路由"""
from collections.abc import AsyncIterator

from fastapi import APIRouter, HTTPException
import json
import time
import uuid

from starlette.responses import StreamingResponse

from app.core.errors import GatewayError
from app.models import LLMResponse
from app.models.request import LLMRequest
from app.models.model_config import ModelConfig
from app.providers.gateway import LLMGateway
from app.services.prompt_service import build_messages
import structlog

logger = structlog.get_logger()
router = APIRouter(prefix="/chat", tags=["Chat"])

# 网关编排层实例：按 request.model 动态解析候选模型，再按 model.provider 选适配器。
# 接入新供应商只需实现 Provider 并注册，此处无需改动。
gateway_provider = LLMGateway()

# 请求级默认能力；具体模型可在 model_settings.extra_params 中覆盖
DEFAULT_MODEL_CONFIG = ModelConfig(supports_structured_output=True)

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",  # 禁用 nginx 缓冲
}


async def _sse_stream(source: AsyncIterator[str]) -> AsyncIterator[str]:
    """把供应商增量文本包装成标准 SSE 帧：data: {"token": ...}，末尾 data: [DONE]。"""
    try:
        async for token in source:
            yield f"data: {json.dumps({'token': token}, ensure_ascii=False)}\n\n"
        yield "data: [DONE]\n\n"
    except GatewayError as exc:
        # 流已开始后无法再改 HTTP 状态码，用错误帧告知客户端
        payload = json.dumps({"error": exc.code, "message": exc.message}, ensure_ascii=False)
        yield f"data: {payload}\n\n"


@router.post("/v1/llm", response_model=LLMResponse)
async def chat(request: LLMRequest):
    """统一聊天接口——一次返回完整结果；流式请求请改用 /v1/llm/stream

    底层协议（OpenAI Chat Completions / Responses）由网关按模型配置内部选择，
    调用方无需感知，输入输出保持一致；model 为模型组名，不存在时返回 404。

    请求示例:
```json
    {
      "model": "prod-chat",
      "messages": [
        {"role": "system", "content": "你是 Python 助手"},
        {"role": "user", "content": "写一个快排"}
      ],
      "response_format": {"type": "json_object"}
    }
    """
    try:
        model_config = DEFAULT_MODEL_CONFIG

        if request.stream:
            # 本接口只做一次性返回，流式由专用接口负责，避免调用方误用
            raise GatewayError(
                "stream_not_supported",
                "该接口不支持流式返回，请改用 POST /chat/v1/llm/stream 接口",
                status_code=400,
            )

        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文
        request.messages = build_messages(request)

        started = time.perf_counter()
        model_name, content, usage = await gateway_provider.complete(
            request, model_config, request.timeout_seconds, request.structured_output()
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "chat.completed",
            model_name=model_name,
            latency_ms=latency_ms,
        )

        return LLMResponse(
            request_id=f"chat-{uuid.uuid4().hex[:8]}",
            model=model_name,
            content=content,
            usage=usage,
            latency_ms=latency_ms,
        )

    except GatewayError:
        raise
    except Exception as e:
        logger.error("chat.unexpected_error", error=str(e))
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {e}")


@router.post("/v1/llm/stream")
async def chat_stream(request: LLMRequest):
    """
    流式聊天接口——通过 SSE 逐 Token 推送
    响应格式: Server - Sent Events
    每条事件格式: data: {"token": "Hello"}\\n\\n
    最终事件: data: [DONE]\\n\\n

    与 /chat/v1/llm 共用同一套网关能力，底层协议同样由网关内部决定。
    """
    # 强制 stream 模式（忽略请求体中的 stream 字段）
    request.stream = True

    try:
        output = request.structured_output()
        # 流式响应无法在断开前校验最终 JSON，与非流式接口保持一致地拒绝结构化输出
        if output is not None:
            raise GatewayError(
                "structured_output_not_supported",
                "流式接口不支持结构化输出（response_format），请改用 POST /chat/v1/llm 接口",
                status_code=400,
            )

        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文
        request.messages = build_messages(request)
        model_config = DEFAULT_MODEL_CONFIG
        return StreamingResponse(
            _sse_stream(
                gateway_provider.stream(
                    request, model_config, request.timeout_seconds, output
                )
            ),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )
    except GatewayError:
        raise
    except Exception as e:
        logger.error("chat_stream.unexpected_error", error=str(e))
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {e}")
