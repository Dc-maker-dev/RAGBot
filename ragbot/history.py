# -*- coding: utf-8 -*-
"""问答记录：把落盘的日志读回来给人看。

注意区分两件事：
- **记录（history）**：发生过什么，只读回放。数据在 `data/logs/trace-*.jsonl`，重启不丢。
- **记忆（memory）**：系统记住用户的偏好/事实，并在下次回答时**用上**。那是另一套东西。

现在没有用户隔离，所有记录混在一起；`session_id` 字段留了位置，等做隔离时按它过滤。
"""
from __future__ import annotations

import json
import os
from pathlib import Path


def _log_dir(log_dir: Path | None = None) -> Path:
    if log_dir is not None:
        return Path(log_dir)
    if os.environ.get("RAGBOT_LOG_DIR"):
        return Path(os.environ["RAGBOT_LOG_DIR"])
    from . import config

    return Path(config.LOG_DIR)


def _read_files(pattern: str, log_dir: Path | None) -> list[dict]:
    rows: list[dict] = []
    for path in sorted(_log_dir(log_dir).glob(pattern)):
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue          # 写了一半的行不该让整页崩掉
    return rows


def load_turns(log_dir: Path | None = None, limit: int = 200,
               session_id: str | None = None) -> list[dict]:
    """按时间倒序返回问答记录，已把 👍/👎 合并进来。"""
    traces = _read_files("trace-*.jsonl", log_dir)
    feedback: dict[str, dict] = {}
    for row in _read_files("feedback-*.jsonl", log_dir):
        turn = row.get("turn_id")
        if turn:
            feedback[turn] = row          # 同一轮以最后一票为准

    turns: list[dict] = []
    for row in reversed(traces):
        if session_id is not None and row.get("session_id") != session_id:
            continue
        turn_id = row.get("turn_id", "")
        vote = feedback.get(turn_id, {})
        slots = row.get("slots") or {}
        turns.append({
            "ts": row.get("ts", ""),
            "question": row.get("query", ""),
            "answer": row.get("answer", ""),
            "kb_id": row.get("kb_id", ""),
            "tier": row.get("tier") or row.get("route", ""),
            "intent": slots.get("intent", ""),
            "latency_ms": row.get("latency_ms", 0),
            "evidence_n": row.get("evidence_n", 0),
            "cache_hit": bool(row.get("cache_hit")),
            "turn_id": turn_id,
            "session_id": row.get("session_id", ""),
            "verdict": vote.get("verdict", ""),
            "expected": vote.get("expected", ""),
        })
        if len(turns) >= limit:
            break
    return turns


def stats(turns: list[dict]) -> dict:
    return {
        "total": len(turns),
        "days": len({turn["ts"][:10] for turn in turns if turn.get("ts")}),
        "up": sum(1 for turn in turns if turn.get("verdict") == "up"),
        "down": sum(1 for turn in turns if turn.get("verdict") == "down"),
        "avg_seconds": round(
            sum(turn.get("latency_ms", 0) for turn in turns) / max(1, len(turns)) / 1000, 1),
    }

def _filter_turns(turns, kb_id=None, verdict=None, since=None, until=None, q=None):
    out = []
    for turn in turns:
        if kb_id and turn.get("kb_id") != kb_id:
            continue
        if verdict and turn.get("verdict") != verdict:
            continue
        day = (turn.get("ts") or "")[:10]
        if since and day and day < since:
            continue
        if until and day and day > until:
            continue
        if q and q not in (turn.get("question") or ""):
            continue
        out.append(turn)
    return out


def find_turn(turn_id: str, log_dir: Path | None = None) -> dict | None:
    """按 turn_id 取完整原始记录（回放用）：槽位、档位、证据、答案、影子预测都在里面。"""
    for row in _read_files("trace-*.jsonl", log_dir):
        if row.get("turn_id") != turn_id:
            continue
        vote = {}
        for fb in _read_files("feedback-*.jsonl", log_dir):
            if fb.get("turn_id") == turn_id:
                vote = fb
        return {"record": row, "feedback": vote}
    return None


def export_turns(out_path, *, fmt: str = "jsonl", log_dir: Path | None = None,
                 limit: int = 100000, **filters) -> int:
    """把过滤后的记录导出成 jsonl 或 csv；返回导出的条数。"""
    import csv
    from pathlib import Path as _Path

    turns = load_turns(log_dir=log_dir, limit=limit)
    turns = _filter_turns(turns, **filters)
    out = _Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "jsonl":
        nl = chr(10)
        out.write_text(nl.join(json.dumps(t, ensure_ascii=False) for t in turns)
                       + (nl if turns else ""), encoding="utf-8")
    elif fmt == "csv":
        fields = ["ts", "kb_id", "intent", "tier", "question", "answer",
                  "evidence_n", "latency_ms", "cache_hit", "verdict", "expected",
                  "turn_id", "session_id"]
        with out.open("w", encoding="utf-8-sig", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            for turn in turns:
                writer.writerow({k: turn.get(k, "") for k in fields})
    else:
        raise ValueError(f"不支持的格式：{fmt}（可选 jsonl / csv）")
    return len(turns)
