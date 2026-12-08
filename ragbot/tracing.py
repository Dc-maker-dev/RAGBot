"""本地 JSONL 运行轨迹；不依赖外部可观测平台。"""
from __future__ import annotations

import json
import re
from collections import deque
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from uuid import uuid4

from .config import DATA_DIR


TRACE_SCHEMA_VERSION = 1
COMPARE_TRACE_SCHEMA_VERSION = 2
TRACE_FILE = DATA_DIR / "traces" / "ragbot.jsonl"
EXPERIMENT_TRACE_FILE = DATA_DIR / "traces" / "experiments.jsonl"
_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)(api[_-]?key\s*[:=]\s*)[^\s,;]+"),
)


def _redact_text(value: str) -> str:
    out = value
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            out = pattern.sub(r"\1[REDACTED]", out)
        else:
            out = pattern.sub("[REDACTED]", out)
    return out


def _safe(value: Any) -> Any:
    """把 dataclass 等转成 JSON 值，并在最终写盘前脱敏。"""
    if is_dataclass(value) and not isinstance(value, type):
        return _safe(asdict(value))
    if isinstance(value, dict):
        return {str(key): _safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_safe(item) for item in value]
    if isinstance(value, str):
        return _redact_text(value)
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return _redact_text(str(value))


def hit_refs(hits: Iterable[Any]) -> list[dict]:
    """trace 只保存复盘所需的 ID/排名/分数，不复制政策正文。"""
    return [
        {
            "id": getattr(hit, "id", ""),
            "rank": getattr(hit, "rank", None),
            "region": getattr(hit, "region", ""),
            "year": getattr(hit, "year", 0),
            "source": getattr(hit, "source", ""),
            "score": getattr(hit, "score", None),
            "score_label": getattr(hit, "score_label", ""),
        }
        for hit in hits
    ]


def make_trace(
    *,
    question: str,
    route: Any,
    filters: dict,
    query_variants: Iterable[str] = (),
    vector_hits: Iterable[Any] = (),
    bm25_hits: Iterable[Any] = (),
    fused_hits: Iterable[Any] = (),
    reranked_hits: Iterable[Any] = (),
    final_context_ids: Iterable[str] = (),
    claims: Iterable[Any] = (),
    validation: dict | None = None,
    latency_ms: dict | None = None,
    errors: Iterable[Any] = (),
    compare_cells: Iterable[dict] | None = None,
) -> dict:
    """构造界面与实验共用的稳定 schema。"""
    record = {
        "schema_version": TRACE_SCHEMA_VERSION,
        "trace_id": uuid4().hex,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "question": question,
        "route": route,
        "filters": filters,
        "query_variants": list(query_variants),
        "vector_hits": hit_refs(vector_hits),
        "bm25_hits": hit_refs(bm25_hits),
        "fused_hits": hit_refs(fused_hits),
        "reranked_hits": hit_refs(reranked_hits),
        "final_context_ids": list(final_context_ids),
        "claims": list(claims),
        "validation": validation or {},
        "latency_ms": latency_ms or {},
        "errors": list(errors),
    }
    if compare_cells is not None:
        record["schema_version"] = COMPARE_TRACE_SCHEMA_VERSION
        record["compare_cells"] = list(compare_cells)
    return _safe(record)


def make_experiment_trace(
    *,
    experiment: str,
    case_id: str,
    repeat: int,
    question: str,
    filters: dict,
    final_context_ids: Iterable[str] = (),
    validation: dict | None = None,
    latency_ms: dict | None = None,
    errors: Iterable[Any] = (),
) -> dict:
    """让实验脚本复用界面相同的 trace schema，而不写入答案正文。"""
    return make_trace(
        question=question,
        route={
            "intent": "experiment",
            "experiment": experiment,
            "case_id": case_id,
            "repeat": repeat,
        },
        filters=filters,
        final_context_ids=final_context_ids,
        validation=validation,
        latency_ms=latency_ms,
        errors=errors,
    )


def write_trace(trace: dict, path: Path = TRACE_FILE) -> str:
    """追加一条并立即 flush；返回 trace_id。"""
    safe_trace = _safe(trace)
    trace_id = safe_trace.get("trace_id")
    if not trace_id:
        raise ValueError("trace 缺少 trace_id")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(safe_trace, ensure_ascii=False) + "\n")
        fh.flush()
    return str(trace_id)


def export_traces_jsonl(
    path: Path = TRACE_FILE,
    *,
    limit: int = 1000,
) -> tuple[bytes, int, int]:
    """导出最近的合法 trace；返回 (UTF-8 数据, 条数, 跳过的坏行数)。

    文件可能被手工修改，所以导出时再次解析和脱敏。限制条数可避免界面因
    长期积累的本地轨迹占用过多内存。
    """
    if limit <= 0:
        raise ValueError("limit 必须大于 0")
    if not path.exists():
        return b"", 0, 0

    records: deque[dict] = deque(maxlen=limit)
    skipped = 0
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                skipped += 1
                continue
            if not isinstance(record, dict) or not record.get("trace_id"):
                skipped += 1
                continue
            records.append(_safe(record))
    payload = "".join(
        json.dumps(record, ensure_ascii=False) + "\n" for record in records
    ).encode("utf-8")
    return payload, len(records), skipped
