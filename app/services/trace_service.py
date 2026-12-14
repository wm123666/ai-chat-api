import logging
from datetime import datetime, timezone
from typing import Literal

from ..config.pricing import PRICE_PER_MILLION
from ..models.message import PromptSelection
from ..models.trace import CallTrace
from ..models.usage import Usage
from ..orm.database import SessionLocal
from ..orm.models import CallTraceRecord


logger = logging.getLogger("llm_gateway")

CALL_TRACES: list[CallTrace] = []


def calculate_cost(model: str | None, usage: Usage) -> float | None:
    """按实际模型和输入输出 Token 计算本次调用成本。

    用量未知（上游未报告）或未实际调用模型时成本同样未知，返回 `None`；
    这与「真实消耗为 0」区分开，避免审计账本把缺失数据算成免费调用。
    """
    if model is None or not usage.is_known:
        return None
    price = PRICE_PER_MILLION.get(model)
    if price is None:
        # 未登记单价的模型不阻断调用，记 0 成本并告警，避免审计逻辑反噬主链路
        logger.warning("price_missing model=%s", model)
        return 0.0
    input_tokens = usage.input_tokens or 0
    output_tokens = usage.output_tokens or 0
    return (input_tokens * price["input"] + output_tokens * price["output"]) / 1_000_000


def record_trace(
    request_id: str,
    requested_model: str,
    actual_model: str | None,
    prompt: PromptSelection | None,
    usage: Usage,
    latency_ms: int,
    attempts: int,
    status: Literal["success", "failed"],
    error_code: str | None = None,
    first_token_ms: int | None = None,
) -> None:
    """留存调用元数据，支持成本、延迟、模型和模板版本治理。"""
    trace = CallTrace(
        request_id=request_id,
        timestamp=datetime.now(timezone.utc),
        requested_model=requested_model,
        actual_model=actual_model,
        prompt_name=prompt.name if prompt else None,
        prompt_version=prompt.version if prompt else None,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cached_tokens=usage.cached_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        cost_usd=calculate_cost(actual_model, usage),
        latency_ms=latency_ms,
        first_token_ms=first_token_ms,
        attempts=attempts,
        status=status,
        error_code=error_code,
    )
    CALL_TRACES.append(trace)
    logger.info("llm_call_trace=%s", trace.model_dump_json())
    _persist_trace(trace)


def record_preprocessing_failure(
    request_id: str,
    requested_model: str,
    prompt: PromptSelection | None,
    error_code: str,
) -> None:
    """记录未进入上游调用的预处理失败（模板渲染、参数组合校验等）。

    这类失败不产生 Token 与模型调用，但同样需要落账，
    否则审计账本会出现「有请求、无记录」的黑洞。
    """
    record_trace(
        request_id=request_id,
        requested_model=requested_model,
        actual_model=None,
        prompt=prompt,
        usage=Usage(),
        latency_ms=0,
        attempts=0,
        status="failed",
        error_code=error_code,
    )


def _persist_trace(trace: CallTrace) -> None:
    """best-effort 落库：审计失败只告警，绝不反噬主调用链路。"""
    db = SessionLocal()
    try:
        db.add(CallTraceRecord(**trace.model_dump()))
        db.commit()
    except Exception:
        db.rollback()
        logger.warning("trace_persist_failed request_id=%s", trace.request_id, exc_info=True)
    finally:
        db.close()


def list_traces() -> list[CallTrace]:
    """返回所有调用审计记录。"""
    return CALL_TRACES