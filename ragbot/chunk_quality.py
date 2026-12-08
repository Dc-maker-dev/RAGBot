# -*- coding: utf-8 -*-
"""片段质量分：把「页眉页脚、纯碎片、只有套话」的块挡在检索池外。

为什么要有（H6, 2026-11-24）：
    近重复检测发现政策库 12.7% 的块是各公告共享的套话段（「纪律与监督」「录用审批」）。
    这类块内容没错，但信息密度低、到处都有，进检索池只会挤掉真正有用的段落。

打分只看文本本身，不调模型：
    0.9+  有数字/字段值、句子完整
    0.5   普通正文
    0.2-  太短、纯标点、整块都是套话

默认不启用（min_quality=0）：先量化，再决定阈值，不要一上来就丢数据。
"""
from __future__ import annotations

import re

# 各公告共享的套话段开头（命中且很短时降分）
BOILERPLATE = (
    "纪律与监督", "监督与纪律", "本公告由", "本公告未尽事宜", "咨询电话",
    "特别提示", "温馨提示", "报考指南", "本公告解释权",
)
_SENTENCE = re.compile(r"[。！？；]")
_DIGIT = re.compile(r"[0-9]")


def score(text: str) -> float:
    """0~1 的信息密度分；越像「有内容的正文」越高。"""
    body = (text or "").strip()
    if not body:
        return 0.0
    length = len(body)
    digits = len(_DIGIT.findall(body))
    if length < 40:
        return 0.65 if digits >= 2 else 0.2
    sentences = len(_SENTENCE.findall(body))
    base = 0.5
    if sentences >= 2:
        base += 0.15
    if digits >= 4:
        base += 0.2
    elif digits >= 2:
        base += 0.1
    if length >= 120:
        base += 0.1
    if length < 80 and digits < 2:
        base -= 0.15
    # 整块以套话开头且没有数字 → 大概率是共用段落
    if any(body.startswith(word) for word in BOILERPLATE) and digits == 0:
        base -= 0.25
    return max(0.0, min(1.0, round(base, 2)))


def keep(text: str, min_quality: float) -> bool:
    """min_quality<=0 时全部保留（默认行为不变）。"""
    if not min_quality or min_quality <= 0:
        return True
    return score(text) >= min_quality


__all__ = ["score", "keep", "BOILERPLATE"]
