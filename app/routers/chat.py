# app/routers/chat.py
"""聊天相关路由"""
from fastapi import APIRouter, HTTPException
import time
import uuid

from starlette.responses import StreamingResponse

from app.core.errors import GatewayError
from app.models import LLMResponse
from app.models.request import LLMRequest
from app.models.model_config import ModelConfig
from app.providers.openai_compatible import OpenAICompatibleProvider
from app.services.prompt_service import build_messages
import structlog

logger = structlog.get_logger()
router = APIRouter(prefix="/chat", tags=["Chat"])

gateway_provider = OpenAICompatibleProvider()
@router.post("/v1/llm", response_model=LLMResponse)
async def chat(request: LLMRequest):
    """普通聊天接口——一次返回完整结果

    请求示例:
 ```json
    {
      "model": "deepseek",
      "messages": [
        {"role": "system", "content": "你是 Python 助手"},
        {"role": "user", "content": "写一个快排"}
      ],
      "temperature": 0.7
    }
    """
    if request.stream:
        # 如果客户端传了 stream=true 但走了普通接口
        # → 引导他们用 /chat/stream
        raise HTTPException(
            status_code=400,
            detail="流式请求请使用 POST /chat/stream 接口",
        )

    try:

        model_config = ModelConfig(
            supports_structured_output=True,
        )
        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文
        request.messages = build_messages(request)
        started = time.perf_counter()
        model_name, content, usage = await gateway_provider.complete(
            request, model_config, request.timeout_seconds, request.response_schema
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "chat_stream.completed",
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
    每条事件格式: data: {"token": "Hello", "model": "deepseek-chat"}\\n\\n
    最终事件: data: [DONE]\\n\\n


    """

# 强制 stream 模式（忽略请求体中的 stream 字段）
    request.stream = True

    try:
        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文
        request.messages = build_messages(request)
        model_config = ModelConfig(supports_structured_output=True)
        return StreamingResponse(
            gateway_provider.stream(request, model_config, request.timeout_seconds, request.response_schema),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",  # 禁用 nginx 缓冲
            },
        )
    except GatewayError:
        raise
    except Exception as e:
        logger.error("chat_stream.unexpected_error", error=str(e))
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {e}")


@router.post("/v1/responses", response_model=LLMResponse)
async def responses(request: LLMRequest):
    """基于 OpenAI Responses API 的普通聊天接口——一次返回完整结果。

    请求体与 /chat/v1/llm 一致，区别在于底层走 Responses API（input / text.format）。
    """
    if request.stream:
        raise HTTPException(
            status_code=400,
            detail="流式请求请使用 POST /chat/v1/responses/stream 接口",
        )

    try:
        model_config = ModelConfig(supports_structured_output=True)
        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文
        request.messages = build_messages(request)
        started = time.perf_counter()
        model_name, content, usage = await gateway_provider.complete_responses(
            request, model_config, request.timeout_seconds, request.response_schema
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "chat.responses.completed",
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
        logger.error("chat.responses.unexpected_error", error=str(e))
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {e}")


@router.post("/v1/responses/stream")
async def responses_stream(request: LLMRequest):
    """基于 OpenAI Responses API 的流式接口，逐块透传上游增量文本。

    请求体与 /chat/v1/llm/stream 一致；响应为原始增量文本，未封装 SSE 帧。
    """
    # 强制 stream 模式（忽略请求体中的 stream 字段）
    request.stream = True

    try:
        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文
        request.messages = build_messages(request)
        model_config = ModelConfig(supports_structured_output=True)
        return StreamingResponse(
            gateway_provider.stream_responses(
                request, model_config, request.timeout_seconds, request.response_schema
            ),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                "Connection": "keep-alive",
                "X-Accel-Buffering": "no",  # 禁用 nginx 缓冲
            },
        )
    except GatewayError:
        raise
    except Exception as e:
        logger.error("chat_responses_stream.unexpected_error", error=str(e))
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {e}")