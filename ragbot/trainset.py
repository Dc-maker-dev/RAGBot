# -*- coding: utf-8 -*-
"""训练集构建：合并、去重、按问法模板整组切分。

为什么单独一个模块（B13, 2026-11-24）：
    这一步以前是散在几个脚本里的：合并、权重过滤、按模板切分各写一遍，
    每次换数据都要重写。现在只做一次，训练脚本和评测脚本都从这里取。
"""
from __future__ import annotations

import json
import random
import re
from pathlib import Path

_WS = re.compile(r"\s+")


def norm_text(text: str) -> str:
    return _WS.sub("", text or "")


def merge(paths, *, keep_conflicts: bool = False, adjudicated=()) -> list[dict]:
    """读多个 jsonl，统一字段，过滤低权重，按文本去重（先出现的赢）。"""
    saved = {norm_text(t) for t in adjudicated}
    rows, seen = [], set()
    for path in paths:
        p = Path(path)
        if not p.exists():
            continue
        for line in p.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            text, label = row.get("text"), row.get("label")
            if not text or not label:
                continue
            if not keep_conflicts and row.get("weight", 1.0) < 0.5 and norm_text(text) not in saved:
                continue
            key = norm_text(text)
            if key in seen:
                continue
            seen.add(key)
            rows.append({"text": text, "label": label,
                         "group": row.get("group") or row.get("template") or text,
                         "source": row.get("source", Path(path).stem)})
    return rows


def split(rows, dev_ratio: float = 0.2, seed: int = 42):
    """按 group 整组切分：同一个问法模板不会同时出现在训练和开发集。"""
    groups = sorted({row["group"] for row in rows})
    random.Random(seed).shuffle(groups)
    dev_groups = set(groups[: int(len(groups) * dev_ratio)])
    train = [r for r in rows if r["group"] not in dev_groups]
    dev = [r for r in rows if r["group"] in dev_groups]
    return train, dev, len(groups)


def stats(rows) -> dict:
    from collections import Counter

    return {"total": len(rows), "labels": dict(Counter(r["label"] for r in rows)),
            "sources": dict(Counter(r["source"] for r in rows))}


__all__ = ["merge", "split", "stats", "norm_text"]
