"""Append-only JSONL traces; no training or analytics side effects."""
import json
import math
import threading
from dataclasses import asdict
from pathlib import Path


class TraceLog:
    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()

    def append(self, *, query, slots, slot_sources, route, judged, latency_ms, extra=None):
        if judged not in {'pass', 'fail'}:
            raise ValueError('judged must be pass or fail')
        if isinstance(latency_ms, bool) or not math.isfinite(latency_ms) or latency_ms < 0:
            raise ValueError('Invalid latency')
        record = dict(query=query, slots=asdict(slots), slot_sources=slot_sources,
                      route=route, judged=judged, latency_ms=latency_ms)
        if extra:
            if not isinstance(extra, dict):
                raise ValueError('extra must be a mapping')
            clash = set(extra) & set(record)
            if clash:
                raise ValueError(f'extra 不能用保留字段：{sorted(clash)}')
            record.update(extra)
        line = json.dumps(record, ensure_ascii=False, allow_nan=False) + '\n'
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open('a', encoding='utf-8') as handle:
                handle.write(line)

    def read(self):
        with self._lock:
            if not self.path.exists():
                return []
            return [json.loads(line) for line in self.path.read_text(encoding='utf-8').splitlines() if line.strip()]


def daily_log(log_dir, day=None):
    """按天分文件：trace-YYYYMMDD.jsonl，避免单文件无限增长。"""
    from datetime import date

    stamp = (day or date.today()).strftime("%Y%m%d")
    return TraceLog(Path(log_dir) / f"trace-{stamp}.jsonl")
