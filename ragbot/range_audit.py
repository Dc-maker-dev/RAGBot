# -*- coding: utf-8 -*-
"""日期区间审计：答案里的区间是否被改写（端点丢失/缩小）。

典型缺陷：上下文写「11月14日9:00至16日16:00」，答案写成「11月14日9:00至16:00」——
把两天缩成一天，读起来通顺、判据也未必发现。这里做确定性核对，不调模型。

判据：答案里的区间若**整段**在上下文出现 → 放行；
      整段不在、但**起点**在 → 判为被改写（端点与原文不一致）。
"""
from __future__ import annotations

import re

_TRANSLATE = str.maketrans({'︰': ':', '∶': ':', '：': ':', '．': '.', '－': '-', '—': '-'})
_RANGE = re.compile(
    r'((?:\d{4}年)?\d{1,2}月\d{1,2}日[^\s。；，]{0,6}?\d{1,2}[:.]\d{2})'
    r'\s*(至|到|-|~|～)\s*'
    r'((?:\d{4}年)?(?:\d{1,2}月)?(?:\d{1,2}日)?[^\s。；，]{0,6}?\d{1,2}[:.]\d{2})'
)


def _norm(text: str) -> str:
    return re.sub(r'\s+', '', str(text or '').translate(_TRANSLATE))


def audit_date_range(answer: str, context: str) -> list[dict]:
    """返回被改写的区间列表；空列表表示没有发现。纯函数，不改答案。"""
    body, ctx = _norm(answer), _norm(context)
    if not ctx:
        return []
    out = []
    for m in _RANGE.finditer(body):
        whole, start, end = m.group(0), m.group(1), m.group(3)
        if whole in ctx:
            continue
        if start in ctx:
            out.append({'answer_range': whole, 'answer_end': end, 'reason': '整段不在原文，但起点在 → 端点被改写'})
    return out
