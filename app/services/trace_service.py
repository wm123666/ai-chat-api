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


def calculate_cost(model: str, usage: Usage) -> float:
    """按实际模型和输入输出 Token 计算本次调用成本。"""
    price = PRICE_PER_MILLION.get(model)
    if price is None:
        # 未登记单价的模型不阻断调用，记 0 成本并告警，避免审计逻辑反噬主链路
        logger.warning("price_missing model=%s", model)
        return 0.0
    return (usage.input_tokens * price["input"] + usage.output_tokens * price["output"]) / 1_000_000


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
        cost_usd=calculate_cost(actual_model, usage) if actual_model else 0,
        latency_ms=latency_ms,
        first_token_ms=first_token_ms,
        attempts=attempts,
        status=status,
        error_code=error_code,
    )
    CALL_TRACES.append(trace)
    logger.info("llm_call_trace=%s", trace.model_dump_json())
    _persist_trace(trace)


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