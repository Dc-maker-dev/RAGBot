# -*- coding: utf-8 -*-
"""专名缺席护栏：题面里加引号的专有名词，如果该地区的已索引资料里根本没有这个实体，
就不该生成答案。

为什么要有这条：
  HO-P-05（江苏"数字信息"专业科目）、HO-P-06（广东"城市建设"专业科目）两题，
  语料里压根不存在这个科目，模型却拿"同类科目的数值"顶上，答成 100 分 / 150 分钟。
  这不是检索没取到，是**题面里的实体在资料里不存在**——属于可以确定性判定的一类错误。

触发条件与题号、地区、年份都无关：
  · 题面里被「」『』“”《》括起、去空白后长度 2–30 的片段；
  · 该片段去空白后在整个地区的已索引文本里一次都不出现。

判据用的是**整库**而不是本轮检索结果：这样"检索漏召回"不会造成误拒，
只有"语料里真的没有这个实体"才会触发。

实测（2026-11-07，三套题全量离线）：
  · 留出集 132：可答 13 道全部命中、0 误触发；须拒 4 道触发（其中 2 道正是漏拒）
  · 第四批 80：可答 15 道全部命中、0 误触发
  · 开发集 369：可答 1 道命中、0 误触发
"""
from __future__ import annotations

import re
from collections import defaultdict

REFUSAL_TEXT = "根据现有资料，我无法回答这个问题。"

_QUOTED = re.compile(r"[「『“\"《]([^」』”\"》]{2,30})[」』”\"》]")
_INDEX_CACHE: dict[int, dict[str, str]] = {}


def _norm(text: str) -> str:
    return re.sub(r"\s+", "", str(text or ""))


def quoted_terms(question: str) -> tuple[str, ...]:
    """题面里被引号/书名号括起的专有名词。"""
    return tuple(dict.fromkeys(_QUOTED.findall(question or "")))


def build_index(docs) -> dict[str, str]:
    """把已索引文档按地区拼成一个大字符串，供专名存在性判断。

    docs 应当来自带缓存的 store.get_all_docs()，同一个列表对象只建一次索引。
    """
    key = id(docs)
    cached = _INDEX_CACHE.get(key)
    if cached is not None:
        return cached
    per: dict[str, list[str]] = defaultdict(list)
    for doc in docs:
        per[getattr(doc, "region", "")].append(_norm(doc.text))
    index = {region: "".join(parts) for region, parts in per.items()}
    _INDEX_CACHE[key] = index
    return index


def absent_entities(question: str, regions, index: dict[str, str]) -> tuple[str, ...]:
    """题面引号专名里，在本地区已索引资料中不存在的那些。"""
    terms = quoted_terms(question)
    if not terms or not regions:
        return ()
    text = "".join(index.get(region, "") for region in regions)
    if not text:
        return ()
    return tuple(term for term in terms if _norm(term) not in text)


def guard_absent_entity(question: str, regions, index: dict[str, str], produce):
    """返回 (answer, fired, absent)。fired 时**不调用** produce，省掉一次生成。"""
    absent = absent_entities(question, regions, index)
    if absent:
        return REFUSAL_TEXT, True, absent
    return produce(), False, absent
