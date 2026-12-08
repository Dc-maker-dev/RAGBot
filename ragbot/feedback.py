# -*- coding: utf-8 -*-
"""答案反馈：👍 / 👎 落盘。

这是训练数据里**唯一能拿到强标签**的渠道——用户说"不对"，比模型自标值钱得多。

一条记录：
    {"ts","turn_id","session_id","kb_id","question","answer","verdict","expected"}

`verdict` 只能是 up / down；down 时 `expected` 尽量让用户填（答案或"应该是什么"）。
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from datetime import date
from pathlib import Path

VERDICTS = ("up", "down")
_LOCK = threading.Lock()


def _log_dir() -> Path:
    if os.environ.get("RAGBOT_LOG_DIR"):
        return Path(os.environ["RAGBOT_LOG_DIR"])
    from . import config

    return Path(config.LOG_DIR)


def record(*, question: str, answer: str, verdict: str, expected: str = "",
           kb_id: str = "", turn_id: str = "", session_id: str = "",
           log_dir: Path | None = None) -> Path:
    """写一条反馈，返回文件路径。参数非法直接抛，不静默吞。"""
    if verdict not in VERDICTS:
        raise ValueError(f"verdict 必须是 {VERDICTS}，收到 {verdict!r}")
    if not isinstance(question, str) or not question.strip():
        raise ValueError("question 不能为空")
    payload = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "turn_id": str(turn_id),
        "session_id": str(session_id),
        "kb_id": str(kb_id),
        "question": question.strip(),
        "answer": (answer or "")[:4000],
        "verdict": verdict,
        "expected": (expected or "").strip()[:2000],
    }
    target = Path(log_dir) / f"feedback-{date.today():%Y%m%d}.jsonl" if log_dir else \
        _log_dir() / f"feedback-{date.today():%Y%m%d}.jsonl"
    target.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    with _LOCK:
        with target.open("a", encoding="utf-8") as handle:
            handle.write(line)
    return target


def load(path: Path) -> list[dict]:
    if not Path(path).exists():
        return []
    return [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines()
            if line.strip()]
