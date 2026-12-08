# -*- coding: utf-8 -*-
"""引用定位：给定证据 id，告诉你它在哪份文件的第几个字。

用途（C13）：前端点一条引用，要能跳到原文那一段。
片段在库里存了 `char_start` / `char_end`（建库时按原文切片算的），
这里只负责把它取出来，并附上原文片段，供界面高亮。

用法：
    from ragbot.citation import locate, locate_many
    info = locate("policy_cn_exam", "policy_cn_exam__0003_0012")
    # {"source_file": "公告_广东2026.txt", "section": "三、报考条件",
    #  "char_start": 1024, "char_end": 1410, "text": "...", "source_url": "..."}
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


class _NullEmbeddings:
    """定位只读 metadata，不需要向量；被调用就报错，防止误触发。"""

    def embed_documents(self, texts):
        raise RuntimeError("引用定位不应该调用 embedding")

    def embed_query(self, text):
        raise RuntimeError("引用定位不应该调用 embedding")


def _open(kb_id: str):
    from langchain_chroma import Chroma
    from ragbot.kb import find_kb

    meta = find_kb(kb_id)
    if not meta:
        raise KeyError(f"注册表里没有 {kb_id}")
    return Chroma(persist_directory=str(meta.path),
                  embedding_function=_NullEmbeddings(),
                  collection_name=meta.collection_name or "langchain")


def _row_to_info(chunk_id: str, text: str, md: dict) -> dict:
    md = md or {}
    start = md.get("char_start")
    end = md.get("char_end")
    return {
        "chunk_id": chunk_id,
        "source_file": md.get("source_file") or md.get("source", ""),
        "section": md.get("section", ""),
        "char_start": int(start) if isinstance(start, (int, float)) else None,
        "char_end": int(end) if isinstance(end, (int, float)) else None,
        "text": text or "",
        "source_url": md.get("source_url", ""),
        "authority": md.get("authority", ""),
        "year": md.get("year", 0),
        "parent_id": md.get("parent_id", ""),
        "kb_id": md.get("kb_id", ""),
    }


def locate_many(kb_id: str, chunk_ids) -> dict[str, dict]:
    """批量定位；不存在的 id 不会出现在结果里（不编空记录）。"""
    ids = [str(i) for i in chunk_ids if i]
    if not ids:
        return {}
    store = _open(kb_id)
    raw = store.get(ids=ids, include=["documents", "metadatas"])
    out = {}
    for chunk_id, text, md in zip(raw.get("ids", []), raw.get("documents", []),
                                  raw.get("metadatas", [])):
        out[chunk_id] = _row_to_info(chunk_id, text, md)
    return out


def locate(kb_id: str, chunk_id: str) -> dict | None:
    return locate_many(kb_id, [chunk_id]).get(str(chunk_id))


__all__ = ["locate", "locate_many"]
