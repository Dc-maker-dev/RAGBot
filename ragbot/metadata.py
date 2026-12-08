# -*- coding: utf-8 -*-
"""元数据覆盖度：这个库到底有多少片段带地区/年度/机构。

用途（H2）：
    检索按 region/year 过滤时，如果库里根本没写这些字段，就会「过滤成 0 条」，
    看起来像检索坏了，其实是元数据缺。这里量化"缺到什么程度"，
    界面可以在缺得厉害时提示，维护者也知道该补哪一列。
"""
from __future__ import annotations

FIELDS = ("region", "year", "authority", "section")


def coverage(docs, fields=FIELDS) -> dict:
    """返回 {字段: 覆盖率 0~1}；空库返回全 0。"""
    docs = list(docs)
    total = len(docs)
    if not total:
        return {name: 0.0 for name in fields}
    out = {}
    for name in fields:
        filled = 0
        for doc in docs:
            value = doc.get(name) if isinstance(doc, dict) else getattr(doc, name, None)
            if isinstance(value, str):
                filled += 1 if value.strip() else 0
            elif isinstance(value, (int, float)):
                filled += 1 if value else 0
            else:
                filled += 1 if value else 0
        out[name] = round(filled / total, 4)
    return out


def weak_fields(cov: dict, threshold: float = 0.5) -> list:
    """覆盖率低于阈值的字段，按覆盖从低到高排。"""
    return [name for name, value in sorted(cov.items(), key=lambda kv: kv[1])
            if value < threshold]


__all__ = ["coverage", "weak_fields", "FIELDS"]
