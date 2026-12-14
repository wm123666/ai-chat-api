# app/routers/chat.py
"""聊天相关路由"""
import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Request
from sqlalchemy import func
from starlette.responses import StreamingResponse

from app.config import get_settings
from app.core.errors import GatewayError
from app.models import LLMResponse
from app.models.request import LLMRequest
from app.models.model_config import ModelConfig
from app.models.model_target import ModelTarget
from app.orm.database import SessionLocal
from app.orm.models import CallTraceRecord, ModelSetting
from app.providers.gateway import LLMGateway
from app.services.prompt_service import build_messages
from app.services.trace_service import record_preprocessing_failure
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

# 成功终态帧：客户端收到它才代表本次流式响应完整结束
SSE_DONE_FRAME = "data: [DONE]\n\n"

# 终态错误帧的 error 码：截断沿用上游原始错误码，未知异常使用固定码
UNKNOWN_ERROR_CODE = "stream_unknown_error"

# 由 finish_reason 归因的终态错误码 -> SSE 终态：
# - 上游明确失败/拦截（content_filter、failed、不支持的结束原因）归为 failed；
# - 内容被长度上限截断或未正常结束归为 truncated。
_FAILED_ERROR_CODES = {
    "CONTENT_FILTERED",
    "UPSTREAM_STREAM_FAILED",
    "UNSUPPORTED_FINISH_REASON",
}
_TRUNCATED_ERROR_CODES = {"OUTPUT_TRUNCATED", "INCOMPLETE_STREAM"}


def _terminal_state(exc: GatewayError, emitted: bool) -> str:
    """结合 finish_reason 归因的错误码与已输出状态，判定本次流的终态。"""
    if exc.code in _FAILED_ERROR_CODES:
        return "failed"
    if exc.code in _TRUNCATED_ERROR_CODES:
        return "truncated"
    # 非 finish_reason 归因的断流：已输出内容即视为截断，否则为失败
    return "truncated" if emitted else "failed"


def _sse_frame(payload: dict[str, Any]) -> str:
    """把结构化数据编码成标准 SSE 帧：`data: JSON` + 空行。"""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _request_id(http_request: Request) -> str:
    """取中间件生成的请求 ID；直接调用路由函数（无中间件）时兜底生成。"""
    return getattr(http_request.state, "request_id", None) or uuid.uuid4().hex


def _prepare_messages(request_id: str, request: LLMRequest) -> None:
    """渲染提示词模板并注入上下文；任何预处理异常都先落账再抛出。"""
    try:
        request.messages = build_messages(request)
    except GatewayError as exc:
        record_preprocessing_failure(request_id, request.model, request.prompt, exc.code)
        raise
    except Exception:
        # 模板库不可用等非业务异常同样记录，避免出现「有请求、无账本」
        record_preprocessing_failure(
            request_id, request.model, request.prompt, "PREPROCESSING_FAILED"
        )
        raise


# ---------------------------------------------------------------------- #
# 模型级 Token 配额：配置在 model_settings.token_quota / quota_period，
# 发起上游调用前按审计账本累计用量校验，耗尽即拒绝，避免超额消费。
# ---------------------------------------------------------------------- #
def _quota_limit(value: object) -> int | None:
    """解析模型配额：None / 非正数 / 脏值都视为不限额。"""
    if value is None:
        return None
    try:
        quota = int(value)
    except (TypeError, ValueError):
        return None
    return quota if quota > 0 else None


def _quota_window_start(period: str | None, now: datetime) -> datetime | None:
    """按配额周期计算统计窗口起点（UTC）；`total` 为累计配额，不设起点。"""
    key = (period or "daily").strip().lower()
    current = now.astimezone(timezone.utc)
    if key == "monthly":
        return current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if key == "total":
        return None
    # 未知周期一律按「当日」处理，避免配置笔误把配额变成永久限额
    return current.replace(hour=0, minute=0, second=0, microsecond=0)


def _used_tokens(model_name: str, since: datetime | None) -> int:
    """统计该物理模型在窗口内已消耗的 Token（输入 + 输出，含重试尝试）。

    审计落库是 best-effort，表不可用或查询失败时按 0 处理并告警，
    避免配额检查反过来阻断主调用链路。
    """
    db = SessionLocal()
    try:
        query = db.query(
            func.coalesce(
                func.sum(
                    func.coalesce(CallTraceRecord.input_tokens, 0)
                    + func.coalesce(CallTraceRecord.output_tokens, 0)
                ),
                0,
            )
        ).filter(CallTraceRecord.actual_model == model_name)
        if since is not None:
            query = query.filter(CallTraceRecord.timestamp >= since)
        return int(query.scalar() or 0)
    except Exception:
        logger.warning("token_quota_check_failed", model=model_name, exc_info=True)
        return 0
    finally:
        db.close()


def _candidate_settings(request: LLMRequest) -> list[ModelSetting]:
    """按 `model_group` 解析组内候选链路；组不存在时返回空列表交由网关报 404。"""
    return get_settings().resolve_candidates(request.model)


def _resolve_quota_candidates(
    request_id: str, request: LLMRequest
) -> list[ModelTarget] | None:
    """发起上游调用前的配额检查，返回仍有余量的候选链。

    - 未配置 `token_quota` 的模型视为不限额，始终保留在候选链中；
    - 当期用量已达配额的模型被剔除，由组内备用模型接管；
    - 全部候选耗尽时不再发起任何上游调用，直接返回 429 并落审计账本；
    - 模型组不存在时返回 None，交由网关按既有逻辑返回 404 `MODEL_NOT_FOUND`。
    """
    settings = _candidate_settings(request)
    if not settings:
        return None

    now = datetime.now(timezone.utc)
    available: list[ModelTarget] = []
    exhausted: list[str] = []
    for setting in settings:
        quota = _quota_limit(setting.token_quota)
        if quota is not None:
            since = _quota_window_start(setting.quota_period, now)
            used = _used_tokens(setting.model_name, since)
            if used >= quota:
                exhausted.append(f"{setting.model_name}({used}/{quota})")
                continue
        available.append(ModelTarget.from_setting(setting))

    if available:
        if exhausted:
            # 部分候选超额：跳过它们继续服务，避免配额耗尽的模型仍被调用
            logger.warning(
                "chat.candidates_over_quota",
                model=request.model,
                skipped=exhausted,
            )
        return available

    logger.warning(
        "chat.token_quota_exceeded",
        model=request.model,
        exhausted=exhausted,
    )
    record_preprocessing_failure(
        request_id, request.model, request.prompt, "TOKEN_QUOTA_EXCEEDED"
    )
    raise GatewayError(
        "TOKEN_QUOTA_EXCEEDED",
        f"模型组 {request.model} 的 Token 配额已用尽，请稍后重试或调整配额",
        status_code=429,
    )


async def _sse_stream(
    source: AsyncIterator[str], request_id: str | None = None
) -> AsyncIterator[str]:
    """把供应商增量文本包装成标准 SSE 帧，并为每种终态给出确定的收尾。

    终态约定（客户端以「是否收到 [DONE]」判断响应是否完整）：

    - 成功：上游正常迭代结束且 finish_reason 为 stop，以 `data: [DONE]` 收尾；
    - 失败：首个 token 之前就出错，或上游以 content_filter / failed 等非正常
      finish_reason 结束；错误帧 `terminal=failed`，附带原始错误码与 finish_reason；
    - 截断：已输出部分 token 后上游断流，或 finish_reason 为 length 等内容不完整，
      错误帧 `terminal=truncated`，客户端应丢弃或标记已收到的内容；
    - 未知：未归类的异常，错误帧 `terminal=unknown`，并记录异常堆栈；
    - 客户端主动断开（CancelledError / GeneratorExit）不是服务端终态：
      连接已不可写，只记录日志并关闭上游迭代器，避免限流名额泄漏。

    异常终态不输出 `[DONE]`，避免客户端把残缺内容误判为完整响应。
    """
    emitted = False
    try:
        # aclosing 保证客户端断开或写入失败时立即关闭上游迭代器，
        # 触发网关的 finally 归还并发名额，而不是等待 GC 回收。
        async with aclosing(source) as stream:
            async for token in stream:
                # 先置位再推送：yield 会让出控制权，此期间可能被取消
                emitted = True
                yield _sse_frame({"token": token})
    except (asyncio.CancelledError, GeneratorExit):
        # 客户端断开/服务关闭：连接已无法写入，不再尝试发送终态帧
        logger.info("chat_stream.client_disconnected", emitted=emitted)
        raise
    except GatewayError as exc:
        terminal = _terminal_state(exc, emitted)
        payload: dict[str, Any] = {
            "error": exc.code,
            "message": exc.message,
            "terminal": terminal,
        }
        # 终态帧带上请求 ID，便于与审计账本、统计查询交叉核对
        if request_id is not None:
            payload["request_id"] = request_id
        # finish_reason 归因的终态把原始结束原因透传给客户端
        if exc.finish_reason is not None:
            payload["finish_reason"] = exc.finish_reason
        logger.warning(
            f"chat_stream.{terminal}",
            error_code=exc.code,
            finish_reason=exc.finish_reason,
            message=exc.message,
        )
        yield _sse_frame(payload)
        return
    except Exception as exc:
        # 未归类的异常：兜底成 utf-8 可解析的终态帧，避免连接被硬切断
        logger.error(
            "chat_stream.unknown_error",
            error=str(exc),
            error_type=type(exc).__name__,
            emitted=emitted,
            exc_info=True,
        )
        yield _sse_frame(
            {
                "error": UNKNOWN_ERROR_CODE,
                "message": "流式响应发生未知异常"
                + ("，已输出的内容不完整" if emitted else ""),
                "terminal": "unknown",
                **({"request_id": request_id} if request_id is not None else {}),
            }
        )
        return
    # 成功终态：放在 try 之外，避免客户端收到 [DONE] 后关闭连接被误记为断开
    yield SSE_DONE_FRAME


@router.post("/v1/llm", response_model=LLMResponse)
async def chat(request: LLMRequest, http_request: Request):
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
    request_id = _request_id(http_request)
    try:
        model_config = DEFAULT_MODEL_CONFIG

        if request.stream:
            # 本接口只做一次性返回，流式由专用接口负责，避免调用方误用
            record_preprocessing_failure(
                request_id, request.model, request.prompt, "stream_not_supported"
            )
            raise GatewayError(
                "stream_not_supported",
                "该接口不支持流式返回，请改用 POST /chat/v1/llm/stream 接口",
                status_code=400,
            )

        # 配额检查先于模板渲染与上游调用：超额时不再产生任何模型开销
        candidates = _resolve_quota_candidates(request_id, request)

        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文；
        # 模板缺失/变量不足等预处理失败同样落账，避免审计出现无记录请求
        _prepare_messages(request_id, request)

        started = time.perf_counter()
        model_name, content, usage = await gateway_provider.complete(
            request,
            model_config,
            request.timeout_seconds,
            request.structured_output(),
            request_id=request_id,
            candidates=candidates,
        )
        latency_ms = int((time.perf_counter() - started) * 1000)
        logger.info(
            "chat.completed",
            model_name=model_name,
            latency_ms=latency_ms,
        )

        return LLMResponse(
            request_id=request_id,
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
async def chat_stream(request: LLMRequest, http_request: Request):
    """
    流式聊天接口——通过 SSE 逐 Token 推送
    响应格式: Server - Sent Events
    每条事件格式: data: {"token": "Hello"}\\n\\n

    终态约定：
    - 完整结束: data: [DONE]\\n\\n
    - 未输出任何内容即失败，或上游以 content_filter / failed 结束:
      data: {"error": "原始错误码", "message": "...", "terminal": "failed", "finish_reason": "..."}
    - 已输出部分内容后断流，或 finish_reason 为 length:
      data: {"error": "原始错误码", "message": "...", "terminal": "truncated", "finish_reason": "length"}
    - 未归类的异常:
      data: {"error": "stream_unknown_error", "message": "...", "terminal": "unknown"}
    异常终态不会输出 [DONE]，客户端据此判断内容是否完整；
    客户端主动断开时连接已关闭，不再发送终态帧。

    与 /chat/v1/llm 共用同一套网关能力，底层协议同样由网关内部决定。
    """
    # 强制 stream 模式（忽略请求体中的 stream 字段）
    request.stream = True
    request_id = _request_id(http_request)

    try:
        output = request.structured_output()
        # 流式响应无法在断开前校验最终 JSON，与非流式接口保持一致地拒绝结构化输出
        if output is not None:
            record_preprocessing_failure(
                request_id, request.model, request.prompt, "structured_output_not_supported"
            )
            raise GatewayError(
                "structured_output_not_supported",
                "流式接口不支持结构化输出（response_format），请改用 POST /chat/v1/llm 接口",
                status_code=400,
            )

        # 配额检查先于模板渲染与推流：超额时在建立 SSE 连接前直接返回 429
        candidates = _resolve_quota_candidates(request_id, request)

        # 按 prompt 选择从数据库模板渲染系统提示词并注入上下文；
        # 模板缺失/变量不足等预处理失败同样落账，避免审计出现无记录请求
        _prepare_messages(request_id, request)
        model_config = DEFAULT_MODEL_CONFIG
        return StreamingResponse(
            _sse_stream(
                gateway_provider.stream(
                    request,
                    model_config,
                    request.timeout_seconds,
                    output,
                    request_id=request_id,
                    candidates=candidates,
                ),
                request_id,
            ),
            media_type="text/event-stream",
            headers=SSE_HEADERS,
        )
    except GatewayError:
        raise
    except Exception as e:
        logger.error("chat_stream.unexpected_error", error=str(e))
        raise HTTPException(status_code=500, detail=f"服务器内部错误: {e}")
