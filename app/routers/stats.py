"""调用审计统计：按模型与提示词模板聚合 Token、成本、延迟与错误码。"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from ..orm.database import get_db
from ..orm.models import CallTraceRecord

router = APIRouter(prefix="/stats", tags=["Stats"])


def _aggregate(rows: list[CallTraceRecord]) -> dict:
    """把一组审计记录聚合成调用次数、Token、成本、延迟与错误码分布。"""
    calls = len(rows)
    latencies = [row.latency_ms for row in rows]
    first_tokens = [row.first_token_ms for row in rows if row.first_token_ms is not None]
    errors = Counter(row.error_code for row in rows if row.error_code)
    return {
        "calls": calls,
        "input_tokens": sum(row.input_tokens for row in rows),
        "output_tokens": sum(row.output_tokens for row in rows),
        "cost_usd": round(sum(row.cost_usd for row in rows), 6),
        "avg_latency_ms": round(sum(latencies) / calls, 1) if calls else None,
        "avg_first_token_ms": (
            round(sum(first_tokens) / len(first_tokens), 1) if first_tokens else None
        ),
        "error_codes": dict(errors),
    }


@router.get("/traces")
def trace_stats(
    hours: int = Query(default=24, ge=1, le=24 * 30, description="统计最近多少小时"),
    db: Session = Depends(get_db),
):
    """返回最近 N 小时的调用审计聚合，按模型与模板维度拆分。"""
    since = datetime.now(timezone.utc) - timedelta(hours=hours)
    rows = (
        db.query(CallTraceRecord)
        .filter(CallTraceRecord.timestamp >= since)
        .order_by(CallTraceRecord.timestamp.desc())
        .all()
    )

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
        "total": _aggregate(rows),
        "by_model": {key: _aggregate(items) for key, items in by_model.items()},
        "by_prompt": {key: _aggregate(items) for key, items in by_prompt.items()},
    }
