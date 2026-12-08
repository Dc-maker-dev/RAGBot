"""对比格的候选与有效引用分开留痕，不补造旧 trace 缺失的信息。"""
from __future__ import annotations

import hashlib
from typing import Any

from .tracing import hit_refs

# 只有这几类错误会把模型草稿里的成句内容回显出来；其余原因不含正文，保持可读。
_REDACT_PREFIXES = ("集合项未在对应引用中出现：",)


def _redact_error(message: str) -> str:
    """把可能含政策正文的回显换成指纹+长度，保留前缀供定位。"""
    for prefix in _REDACT_PREFIXES:
        if message.startswith(prefix):
            payload = message[len(prefix):]
            digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]
            return f"{prefix}[sha={digest} len={len(payload)}]"
    return message


def build_compare_trace_cells(result: Any, filters: dict | None = None) -> list[dict]:
    cells = []
    for cell in result.cells:
        accepted = cell.evidence_status in ("supported", "derived")
        # 旧对象没有 retrieved_hits 时不能把有效引用冒充完整候选池。
        candidates = getattr(cell, "retrieved_hits", ())
        cells.append({
            "region": cell.region,
            "status": cell.evidence_status,
            "filters": {**(filters or {}), "region": cell.region},
            "retrieved_hits": hit_refs(candidates),
            "validated_source_ids": list(cell.source_ids) if accepted else [],
            "validation_errors": [_redact_error(error) for error in cell.validation_errors],
            "error": cell.error,
        })
    return cells


def read_compare_trace_cells(trace: dict) -> list[dict]:
    """schema 1 缺字段返回空列表；不把它解释成当时召回为空。"""
    cells = trace.get("compare_cells", [])
    if not isinstance(cells, list) or any(not isinstance(cell, dict) for cell in cells):
        raise ValueError("compare_cells 必须是对象数组")
    return cells
