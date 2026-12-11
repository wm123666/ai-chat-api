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
    """普通聊天接口——一次返回完整结果；stream=true 时自动切换为 SSE 流式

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
    try:
        model_config = DEFAULT_MODEL_CONFIG
        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文
        request.messages = build_messages(request)

        if request.stream:
            # stream=true 时直接返回 SSE，无需再让客户端改用其它路径
            return StreamingResponse(
                _sse_stream(
                    gateway_provider.stream(
                        request,
                        model_config,
                        request.timeout_seconds,
                        request.response_schema,
                    )
                ),
                media_type="text/event-stream",
                headers=SSE_HEADERS,
            )

        started = time.perf_counter()
        model_name, content, usage = await gateway_provider.complete(
            request, model_config, request.timeout_seconds, request.response_schema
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
    """
# 强制 stream 模式（忽略请求体中的 stream 字段）
    request.stream = True

    try:
        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文
        request.messages = build_messages(request)
        model_config = DEFAULT_MODEL_CONFIG
        return StreamingResponse(
            _sse_stream(
                gateway_provider.stream(
                    request, model_config, request.timeout_seconds, request.response_schema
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
        model_config = DEFAULT_MODEL_CONFIG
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
    """基于 OpenAI Responses API 的流式接口，按标准 SSE 帧推送增量文本。

    请求体与 /chat/v1/llm/stream 一致；帧格式同为 data: {"token": ...}，末尾 data: [DONE]。
    """
    # 强制 stream 模式（忽略请求体中的 stream 字段）
    request.stream = True

    try:
        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文
        request.messages = build_messages(request)
        model_config = DEFAULT_MODEL_CONFIG
        return StreamingResponse(
            _sse_stream(
                gateway_provider.stream_responses(
                    request, model_config, request.timeout_seconds, request.response_schema
                )
            ),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )
    except GatewayError:
        raise
    except Exception as e:
        logger.error("chat_responses_stream.unexpected_error", error=str(e))
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {e}")