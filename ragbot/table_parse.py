# -*- coding: utf-8 -*-
"""表格解析：把 Excel/Word 里「多级表头、合并单元格」的表格整理成规整长表。

H3 的方向（2026-11-24 定）：
    解析层用确定性规则（多级表头展平、合并单元格前向填充）；
    **模型抽取只做兜底**——用户明确接受"不可复现"，所以它可以用，
    但产出必须打 `unverified=True`，不进冻结集、不对外报数。

函数：
    flatten_headers(df)      多级表头 → 单层列名（用「_」连接）
    fill_merged(df, keys)    合并单元格 → 前向填充（keys 是要保持不动的列）
    normalize(df)            上面两步 + 去掉全空行/列
    extract_with_model(text) 模型兜底抽取，返回 unverified 标记
"""
from __future__ import annotations

from typing import Callable


def flatten_headers(df):
    """把 MultiIndex 表头压成「一级_二级」。"""
    columns = []
    for col in df.columns:
        if isinstance(col, tuple):
            parts = [str(part).strip() for part in col if str(part).strip()
                     and not str(part).startswith("Unnamed")]
            columns.append("_".join(parts) if parts else "")
        else:
            columns.append(str(col).strip())
    out = df.copy()
    out.columns = columns
    # 空列名补一个占位，避免 pandas 取值时出现 NaN 列名
    out.columns = [name or f"col{i}" for i, name in enumerate(out.columns)]
    return out


def fill_merged(df, keys=()):
    """合并单元格在 pandas 里表现为「只有第一行有值」，这里前向填充。

    keys 里的列（比如年份、地区）不填——它们的空值通常表示"不属于上一行"，
    填了会造出假数据。
    """
    out = df.copy()
    skip = set(keys or ())
    for name in out.columns:
        if name in skip:
            continue
        out[name] = out[name].ffill()
    return out


def normalize(df, keys=()):
    out = flatten_headers(df)
    # 先丢全空行再填充：反过来会把空行填出值，导致空行永远删不掉。
    out = out.dropna(how="all").dropna(axis=1, how="all")
    out = fill_merged(out, keys=keys)
    out = out[out.astype(str).apply(lambda row: row.str.strip().ne("").any(), axis=1)]
    return out.reset_index(drop=True)


def extract_with_model(text: str, *, llm: Callable | None = None,
                       max_rows: int = 200) -> dict:
    """兜底：让模型把表格文本抽成 columns/rows。

    返回 {"columns": [...], "rows": [[...]], "unverified": True}；
    抽取失败返回 {"columns": [], "rows": [], "unverified": True, "error": ...}。
    """
    if llm is None:
        from .llm import chat_once as llm

    prompt = (
        "把下面的表格内容转成 JSON：{\"columns\": [...], \"rows\": [[...]]}。"
        "合并单元格请按上一行/左列继承填充；只输出 JSON，不要解释。"
    )
    try:
        raw = llm([{"role": "user", "content": prompt + "\n\n" + (text or "")[:4000]}])
    except Exception as exc:                                     # noqa: BLE001
        return {"columns": [], "rows": [], "unverified": True,
                "error": f"{type(exc).__name__}: {exc}"}
    import json
    import re

    match = re.search(r"\{.*\}", raw or "", re.S)
    if not match:
        return {"columns": [], "rows": [], "unverified": True, "error": "模型没吐 JSON"}
    try:
        data = json.loads(match.group(0))
    except ValueError as exc:
        return {"columns": [], "rows": [], "unverified": True, "error": f"JSON 解析失败：{exc}"}
    columns = [str(c) for c in (data.get("columns") or [])]
    rows = [list(r) for r in (data.get("rows") or [])][:max_rows]
    width = len(columns)
    rows = [r + [""] * (width - len(r)) if len(r) < width else r[:width] for r in rows]
    return {"columns": columns, "rows": rows, "unverified": True}


__all__ = ["flatten_headers", "fill_merged", "normalize", "extract_with_model"]
