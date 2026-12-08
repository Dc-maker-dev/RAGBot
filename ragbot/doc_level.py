# -*- coding: utf-8 -*-
"""文档层级：同一地区里"省级文件"与"市州文件"混在一起时，按层级收窄检索范围。

为什么要有：
  四川语料里有 3 份省级、45 份市州公告，措辞几乎一样。按语义相似度检索时，
  市州文件因为数量多而挤掉省级文件——问"四川省专项招录"却检索到南充、宜宾的公告。

规则（机制级，与题号无关）：
  · 只有"下级文件数 > 省级文件数 × 3"的地区才启用（目前只有四川）
  · 题面点名了某个市/州 → 不干预（用户问的就是那个市）
  · 其余情况 → 只检索省级文件

实测（2026-11-09，四川 10 道可判题）：金标证据进入上下文的比例 7/10 → 9/10。
分数层面未见提升，因为命中的题里有题面称谓在语料中不存在（不可解）。
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

INDEX = Path(__file__).resolve().parents[1] / "data" / "doc_level_index.json"


@lru_cache(maxsize=1)
def _index() -> dict:
    try:
        return json.loads(INDEX.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {"imbalanced": [], "prov": {}, "cities": {}}


def filter_sources(question: str, region: str | None, sources: list[str] | None):
    """返回收窄后的来源清单；不需要收窄时原样返回。"""
    if not region or sources:
        return sources
    idx = _index()
    if region not in idx["imbalanced"]:
        return sources
    if any(city in question for city in idx["cities"].get(region, [])):
        return sources
    prov = idx["prov"].get(region)
    return list(prov) if prov else sources
