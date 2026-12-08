# -*- coding: utf-8 -*-
"""资料大纲：把切片自带的 region / year / source_file / section 拼成一棵树。

为什么不用模型（2026-12-06）：大纲要回答的是「这份资料里有什么」，
而不是「这段话该怎么写」。切片时就记下了层级和顺序，重新聚合就能得到
稳定、可复现的大纲；交给模型生成反而会出现「大纲里有、原文里没有」。
"""
from __future__ import annotations

import threading
import time

LEVELS = ("region", "year", "source_file", "section")
_CACHE = {}
_LOCK = threading.Lock()
_TTL = 900


def _metas(kb_id: str) -> list:
    """读一个库的全部切片元数据 + 正文（带缓存；建一次约 2–3 秒）。

    大纲要能展开看正文，所以这里把 documents 一起取回来；17,990 片约 9 MB，
    一次取完缓存 15 分钟，比每个节点单独查一次便宜得多。
    """
    now = time.time()
    with _LOCK:
        hit = _CACHE.get(kb_id)
        if hit and now - hit[0] < _TTL:
            return hit[1]
    from ragbot.store import get_store_for

    store = get_store_for(kb_id)
    collection = getattr(store, "_collection", None)
    if collection is None:
        return []
    got = collection.get(include=["metadatas", "documents"])
    metas = got.get("metadatas") or []
    docs = got.get("documents") or []
    rows = []
    for index, meta in enumerate(metas):
        row = dict(meta or {})
        row["text"] = docs[index] if index < len(docs) else ""
        rows.append(row)
    with _LOCK:
        _CACHE[kb_id] = (now, rows)
    return rows


def _node(title: str, path: dict | None = None, level: int = -1) -> dict:
    return {"title": title, "count": 0, "children": {}, "path": dict(path or {}),
            "preview": "", "lvl": level}


def _finish(node: dict, depth: int = 0) -> list:
    out = []
    for child in node["children"].values():
        title = child["title"]
        if child["lvl"] >= 3 and len(title) > 80:
            title = title[:80] + "…"
        item = {"title": title, "count": child["count"], "lvl": child["lvl"],
                "path": child["path"]}
        # 正文预览只在地区/年度层给：章节层有 8 千多个节点，每个塞 160 字会把
        # 响应从 4 MB 推到 6 MB，而前端本来也只显示前两层。
        if depth <= 1 and child["preview"]:
            item["preview"] = child["preview"]
        kids = _finish(child, depth + 1)
        if kids:
            item["children"] = kids
            item["count"] = child["count"] or sum(k["count"] for k in kids)
            if not item.get("preview") and depth <= 1:
                item["preview"] = kids[0].get("preview", "")
        out.append(item)
    # 第一层按体量排（先看最大的地区/文件）；更深的层保持文档原有顺序，
    # 大纲的顺序本身就是信息，不能按数量打乱。
    if depth == 0:
        out.sort(key=lambda item: item["count"], reverse=True)
    return out


def build(kb_id: str, *, region: str = "", year: str = "", query: str = "") -> dict:
    if query:
        # 「围绕这个问题，资料里讲了哪几块」：用检索结果反推它们所在的位置
        from ragbot import retrievers

        hits = retrievers.search_hybrid_for(kb_id, query, k=40) if kb_id else []
        metas = [{"region": h.region, "year": h.year, "source_file": h.source,
                  "section": h.section} for h in hits]
    else:
        metas = _metas(kb_id)
    if not metas:
        return {"kb": kb_id, "total": 0, "tree": []}
    if region:
        metas = [m for m in metas if str(m.get("region", "")) == region]
    if year:
        metas = [m for m in metas if str(m.get("year", "")) == str(year)]
    root = _node("")
    for meta in metas:
        cursor = root
        chain = [root]
        text = str(meta.get("text") or "").strip()
        for level_index, level in enumerate(LEVELS):
            value = str(meta.get(level, "") or "").strip()
            if not value or value == "-":
                continue
            path = dict(cursor["path"])
            path[level] = value
            cursor = cursor["children"].setdefault(value, _node(value, path, level_index))
            chain.append(cursor)
        cursor["count"] += 1
        # 第一段正文往上冒泡：地区/年度层也要能看到一句预览，不能等展开到章节层。
        if text:
            for node in chain:
                if not node["preview"]:
                    node["preview"] = text[:160]
    return {"kb": kb_id, "total": len(metas), "tree": _finish(root)}


def excerpt(kb_id: str, *, region: str = "", year: str = "",
            source_file: str = "", section: str = "", limit: int = 12) -> dict:
    """某个大纲节点下的正文片段（点击节点时看）。"""
    metas = _metas(kb_id)
    if not metas:
        return {"kb": kb_id, "total": 0, "items": []}
    needles = {"region": region, "year": year,
               "source_file": source_file, "section": section}
    rows = [row for row in metas
            if all(not value or str(row.get(key, "") or "") == value
                   for key, value in needles.items())]
    items = []
    for row in rows[:max(1, min(40, int(limit or 12)))]:
        items.append({
            "text": str(row.get("text") or "")[:900],
            "source_file": str(row.get("source_file") or row.get("source") or ""),
            "section": str(row.get("section") or ""),
            "region": str(row.get("region") or ""),
            "year": str(row.get("year") or ""),
        })
    return {"kb": kb_id, "total": len(rows), "items": items}


def facets(kb_id: str) -> dict:
    """可选的筛选范围：地区 / 年度（给前端下拉用）。"""
    metas = _metas(kb_id)
    regions, years = set(), set()
    for meta in metas:
        value = str(meta.get("region", "") or "").strip()
        if value and value != "-":
            regions.add(value)
        value = str(meta.get("year", "") or "").strip()
        if value and value not in ("-", "0"):
            years.add(value)
    return {"regions": sorted(regions), "years": sorted(years, reverse=True)}


def clear_cache() -> None:
    with _LOCK:
        _CACHE.clear()
