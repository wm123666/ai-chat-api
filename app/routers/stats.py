"""调用审计统计：按模型与提示词模板聚合 Token、成本、延迟与错误码。

Token 与成本字段允许为 `NULL`（上游未报告用量 / 无法核算成本）。
聚合时只对已知值求和，并单独给出未知条数，避免把缺失数据当成 0 消耗。
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..orm.database import get_db
from ..orm.models import CallTraceRecord

router = APIRouter(prefix="/stats", tags=["Stats"])


def _sum_known(rows: list[CallTraceRecord], attr: str) -> int | float | None:
    """只累加已知值；有记录但全部未知时返回 None，无记录时返回 0。"""
    if not rows:
        return 0
    values = [
        getattr(row, attr) for row in rows if getattr(row, attr) is not None
    ]
    return sum(values) if values else None


def _aggregate(rows: list[CallTraceRecord]) -> dict:
    """把一组审计记录聚合成调用次数、Token、成本、延迟与错误码分布。"""
    calls = len(rows)
    latencies = [row.latency_ms for row in rows]
    first_tokens = [row.first_token_ms for row in rows if row.first_token_ms is not None]
    errors = Counter(row.error_code for row in rows if row.error_code)
    cost = _sum_known(rows, "cost_usd")
    return {
        "calls": calls,
        "input_tokens": _sum_known(rows, "input_tokens"),
        "output_tokens": _sum_known(rows, "output_tokens"),
        "cached_tokens": _sum_known(rows, "cached_tokens"),
        "reasoning_tokens": _sum_known(rows, "reasoning_tokens"),
        "unknown_usage_calls": sum(
            1 for row in rows if row.input_tokens is None or row.output_tokens is None
        ),
        "cost_usd": round(cost, 6) if cost is not None else None,
        "unknown_cost_calls": sum(1 for row in rows if row.cost_usd is None),
        "avg_latency_ms": round(sum(latencies) / calls, 1) if calls else None,
        "avg_first_token_ms": (
            round(sum(first_tokens) / len(first_tokens), 1) if first_tokens else None
        ),
        "error_codes": dict(errors),
    }


@router.get("/traces")
def trace_stats(
    hours: int = Query(default=24, ge=1, le=24 * 30, description="统计最近多少小时"),
    request_id: str | None = Query(
        default=None,
        max_length=64,
        description="按请求级 ID 过滤，用于与接口响应、审计账本交叉核对",
    ),
    db: Session = Depends(get_db),
):
    """返回最近 N 小时的调用审计聚合，按模型与模板维度拆分。"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    query = db.query(CallTraceRecord).filter(CallTraceRecord.timestamp >= since)
    if request_id:
        query = query.filter(CallTraceRecord.request_id == request_id)
    rows = query.order_by(CallTraceRecord.timestamp.desc()).all()

    by_model: dict[str, list[CallTraceRecord]] = defaultdict(list)
    by_prompt: dict[str, list[CallTraceRecord]] = defaultdict(list)
    for row in rows:
        by_model[row.actual_model or row.requested_model].append(row)
        if row.prompt_name:
            by_prompt[f"{row.prompt_name}@{row.prompt_version or '-'}"].append(row)
        else:
            by_prompt["no_prompt"].append(row)

    return {
        "window_hours": hours,
        "request_id": request_id,
        "total": _aggregate(rows),
        "by_model": {key: _aggregate(items) for key, items in by_model.items()},
        "by_prompt": {key: _aggregate(items) for key, items in by_prompt.items()},
    }
