# -*- coding: utf-8 -*-
"""任意实体的对比：不只按「地区」，也能比两个岗位、两个型号。

为什么现在才做（I2, 2026-11-24）：
    现有对比链路 `compare_regions` 按地区切分检索。迁移实验里问
    「Llama 4 Scout 和 Maverick 的上下文长度差多少」，它退化成只答一边。
    根因不是检索差，是链路只认「地区」这一个维度。

做法：
    1. 用实体名在库里筛出提到它的片段（文本包含即可，不依赖 metadata）；
    2. 用建库时算好的字段索引求交集，找共同可比字段；
    3. 两侧各取「字段值 + 原文摘录」，再交给模型组织成对比答案。

不做什么：
    * 不自动猜实体名——实体由调用方给出（问题解析里抽，或界面上指定）；
    * 找不到共同字段就返回 None，让上层回退现有链路。
"""
from __future__ import annotations

import re
from typing import Iterable

DIM_PRIORITY = ("报名时间", "笔试时间", "准考证打印", "年龄", "学历",
                "费用", "合格分数线", "服务年限", "户籍")


def docs_mentioning(docs: Iterable, entity: str, limit: int = 500) -> list:
    """提到该实体的片段：正文包含，或者 region 元数据等于它。

    政策片段常常正文里不写「广东」（地区在 metadata 里），只按文本匹配会漏掉大半。
    """
    if not entity:
        return []
    out = [d for d in docs
           if entity in (getattr(d, "text", "") or "")
           or getattr(d, "region", "") == entity]
    return out[:limit]


def common_fields(docs_a, docs_b) -> list[str]:
    """两侧都有索引值的字段，按优先级排序。"""
    def names(docs):
        out = set()
        for doc in docs:
            out |= set(getattr(doc, "fields", None) or {})
        return out

    shared = names(docs_a) & names(docs_b)
    ordered = [name for name in DIM_PRIORITY if name in shared]
    ordered += sorted(shared - set(ordered))
    return ordered


def pick_value(docs, dim: str, years=None) -> dict | None:
    """在若干片段里取该字段的第一个值（带出处）。

    years 非空时要求「年份对得上」：片段的 year 元数据命中，或者值本身写着该年份。
    这是为了避免问 2026 却拿 2024 的值——实测踩过。
    """
    wanted = {str(y) for y in (years or ())}
    for doc in docs:
        entry = (getattr(doc, "fields", None) or {}).get(dim)
        if not (isinstance(entry, dict) and entry.get("value")):
            continue
        value = str(entry["value"])
        if wanted:
            year_meta = getattr(doc, "year", 0)
            if year_meta:
                if str(year_meta) not in wanted:
                    continue
            elif not any(y in value for y in wanted):
                continue
        return {"value": entry["value"], "source_id": getattr(doc, "id", ""),
                "source": getattr(doc, "source", ""),
                "year": getattr(doc, "year", 0),
                "text": (getattr(doc, "text", "") or "")[:200]}
    return None


def infer_dim(question: str) -> str | None:
    """问题里明确提到某个字段，就优先用它——比按优先级猜更可靠。"""
    text = question or ""
    for name in DIM_PRIORITY:
        if name in text:
            return name
    return None


def _same_year(docs, years):
    """只保留目标年份的片段。

    返回 None 表示「这个实体在库里根本没有目标年份的片段」——
    调用方据此直接放弃，而不是拿别的年份来凑。
    年份元数据全为 0（老库没写）时视为未知，原样返回。
    """
    wanted = {str(y) for y in (years or ())}
    prefer = [d for d in docs if str(getattr(d, "year", 0)) in wanted]
    if prefer:
        return prefer
    if any(getattr(d, "year", 0) for d in docs):
        return None
    return docs


def build(kb_id: str, entity_a: str, entity_b: str, dim: str | None = None,
          question: str = "", require_dim: bool = False) -> dict | None:
    """返回 {"dimension", "a", "b", "evidence"}；找不到就 None。

    `require_dim=True`：问题里必须点名字段才比。实测「广东和江苏行测政策有什么不一样」
    会被猜成「报名时间」——两侧碰巧都有这个字段，就答了一个没问的东西。
    """
    from ragbot.store import get_all_docs_for

    dim = dim or infer_dim(question)
    if require_dim and not dim:
        return None
    docs = get_all_docs_for(kb_id)
    docs_a = docs_mentioning(docs, entity_a)
    docs_b = docs_mentioning(docs, entity_b)
    years = set(re.findall(r"20\d{2}", question or ""))
    if years:
        docs_a = _same_year(docs_a, years)
        docs_b = _same_year(docs_b, years)
        if docs_a is None or docs_b is None:
            return None      # 问的是某一年、库里没有该年度的片段：不跨年硬答
    else:
        # 没指定年份时，优先选「两边都有」的最近年度，避免拿 2024 和 2026 对拼
        years_a = {getattr(d, "year", 0) for d in docs_a if getattr(d, "year", 0)}
        years_b = {getattr(d, "year", 0) for d in docs_b if getattr(d, "year", 0)}
        common = years_a & years_b
        if common:
            picked = {max(common)}
            docs_a = _same_year(docs_a, picked) or docs_a
            docs_b = _same_year(docs_b, picked) or docs_b
    if not docs_a or not docs_b:
        return None
    dims = [dim] if dim else common_fields(docs_a, docs_b)
    for name in dims:
        if not name:
            continue
        side_a = pick_value(docs_a, name, years)
        side_b = pick_value(docs_b, name, years)
        if side_a and side_b:
            return {"dimension": name, "entity_a": entity_a, "entity_b": entity_b,
                    "a": side_a, "b": side_b,
                    "evidence": [{"id": side_a["source_id"], "source": side_a["source"],
                                  "text": side_a["text"]},
                                 {"id": side_b["source_id"], "source": side_b["source"],
                                  "text": side_b["text"]}]}
    return None


def answer(kb_id: str, entity_a: str, entity_b: str, dim: str | None = None,
           llm=None, question: str = "", require_dim: bool = False) -> dict | None:
    """生成对比答案；没有可比字段返回 None。

    答案用确定性模板拼出来（值 + 是否相同），不让模型再组织语言——
    否则它会把「本科以上」和「本科及以上」解释成「一个高一个低」。
    """
    built = build(kb_id, entity_a, entity_b, dim, question=question,
                  require_dim=require_dim)
    if built is None:
        return None
    va, vb = built["a"]["value"], built["b"]["value"]
    same = "".join(str(va).split()) == "".join(str(vb).split())
    # 带上年度：不写年度时取的是「两边都有值的最近一年」，不标出来会被当成当年
    suffix = ""
    if built["a"].get("year"):
        suffix = f"（{built['a']['year']}年）"
    head = (f"{built['entity_a']}的{built['dimension']}{suffix}：{va}；"
            f"{built['entity_b']}的{built['dimension']}{suffix}：{vb}。")
    return {**built, "answer": head + ("两者相同。" if same else "两者不同。"),
            "same": same}


__all__ = ["docs_mentioning", "common_fields", "pick_value", "infer_dim", "build", "answer"]
