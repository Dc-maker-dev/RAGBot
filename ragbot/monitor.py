# -*- coding: utf-8 -*-
"""从问答日志算运行指标：每天多少条、延迟分位、缓存命中、低置信度、差评。

用法（代码 / 命令行见 scripts/monitor.py）：
    from ragbot.monitor import summary
    summary()

注意：这是**从本地日志算出来的**，不是线上监控；日志不存在时返回空指标。
"""
from __future__ import annotations

import collections
from pathlib import Path


def _percentile(values, pct):
    if not values:
        return 0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((pct / 100) * (len(ordered) - 1)))))
    return ordered[index]


def summary(log_dir: Path | None = None, days: int = 7) -> dict:
    from .history import load_turns

    turns = load_turns(log_dir=log_dir, limit=100000)
    total = len(turns)
    latencies = [t.get("latency_ms") or 0 for t in turns if (t.get("latency_ms") or 0) > 0]
    by_day = collections.Counter((t.get("ts") or "")[:10] for t in turns if t.get("ts"))
    recent_days = sorted(by_day)[-days:]
    return {
        "total": total,
        "days": len(by_day),
        "by_day": {day: by_day[day] for day in recent_days},
        "latency_p50_ms": _percentile(latencies, 50),
        "latency_p90_ms": _percentile(latencies, 90),
        "cache_hit_rate": round(sum(1 for t in turns if t.get("cache_hit")) / total, 4) if total else 0.0,
        "down_votes": sum(1 for t in turns if t.get("verdict") == "down"),
        "up_votes": sum(1 for t in turns if t.get("verdict") == "up"),
    }


__all__ = ["summary"]
