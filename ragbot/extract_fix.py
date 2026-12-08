# -*- coding: utf-8 -*-
"""确定性抽取修复（T2 沙盒版）：百分比 / 比例，按题面主体锚定。

**不修改任何冻结文件**。这是修复方案的"沙盒验证版"：先证明按主体锚定能把
第九批那 4 道对比题从红变绿，再谈接线与重冻结。

设计（对应方案 §3.2）：
1. 把问题里的主体词抽成"锚点"（去掉地区/年份/疑问虚词）；
2. 在每个分句里找候选值（百分比 / 比例）；
3. 打分 = Σ 锚点长度 / (1 + 锚点到值的距离)，再加句首位置奖励、短句奖励；
4. **不唯一就返回 None**（宁可展示候选，不静默选错）。

真实回放验证：第九批 005/006 应得 60%，001 得 4:1，002 得 3:1。
"""
from __future__ import annotations

import re

_STOP = {
    '多少', '分别', '是否', '相同', '不同', '什么', '以及', '所列', '列出', '判断',
    '各是', '请问', '一下', '公告', '资料', '算法', '职位', '比例', '占比', '权重',
    '人员', '报考', '要求', '规定', '说明', '关于', '以上', '以下',
}

VALUE_MARGIN = 0.5     # 第一名与第二名分差小于它 → 视为不唯一


def _clauses(text: str) -> list[str]:
    return [c.strip() for c in re.split(r'[。；\n]', text or '') if c.strip()]


def _anchors(question: str) -> list[str]:
    """把问题拆成 2–4 字的锚点（n-gram），去掉疑问/连接虚词。

    为什么不是直接抽"连续中文串"：问题里常常连成「笔试成绩占比各是」这种长串，
    在公告原文里根本不出现，锚点就废了。n-gram 才能落到「笔试成绩」「综合成绩」上。
    """
    q = re.sub(r'20\d{2}', ' ', question)
    q = re.sub(r'[^一-龥]', ' ', q)
    bad = set('的是与和及或在中所列各否相同分别判断请给出多问为较是否')
    grams: list[str] = []
    for run in q.split():
        for n in (6, 5, 4, 3, 2):
            for i in range(len(run) - n + 1):
                gram = run[i:i + n]
                if gram in _STOP or any(ch in bad for ch in gram):
                    continue
                if gram not in grams:
                    grams.append(gram)
    return grams


def _anchor_score(clause: str, pos: int, anchors: list[str], weights: dict[str, float]) -> float:
    score = 0.0
    for word in anchors:
        hits = [m.start() for m in re.finditer(re.escape(word), clause)]
        if hits:
            # 方向性：中文里「主体 … 值」是正向表述，值出现在主体**前面**通常不是它的值。
            dist = min((pos - start if pos >= start else abs(pos - start) + 12.0)
                       for start in hits)
            score += weights[word] / (1.0 + dist)
            if min(hits) <= 2:        # 锚点在句首：通用条款通常这么写
                score += 0.5 * weights[word]
    score += 0.1 / (1.0 + len(clause) / 50.0)   # 短句略优（通用条款比特殊条款短）
    return score


def _candidates(text: str, pattern: str, fmt):
    for clause in _clauses(text):
        for m in re.finditer(pattern, clause):
            yield fmt(m), m.start(), clause


def _pick(scored: list[tuple[float, str, object]]) -> tuple[str, object] | None:
    if not scored:
        return None
    scored.sort(key=lambda item: -item[0])
    top, second = scored[0][0], (scored[1][0] if len(scored) > 1 else 0.0)
    # 相对分差：绝对差小但相对领先明显（如 60% 对 40%）仍可判唯一。
    if len(scored) > 1 and (top - second) < max(0.05, top * 0.08):
        return None
    return scored[0][1], scored[0][2]


def _field(hit, name, default=None):
    return hit.get(name, default) if isinstance(hit, dict) else getattr(hit, name, default)


def _pick_across(question: str, hits, pattern: str, fmt):
    anchors = _anchors(question)
    texts = [(hit, _clauses(_field(hit, 'text', '') or '')) for hit in hits]
    # 词频加权：像「复审」「比例」这种满篇都是的词，区分度低；
    # 「需体能测评」这种只出现一两次的，才是真正决定取哪一条的锚点。
    df = {word: sum(1 for _, clauses in texts for clause in clauses if word in clause)
          for word in anchors}
    weights = {word: (len(word) ** 0.5) / (1.0 + df[word]) for word in anchors}

    scored = []
    for hit, clauses in texts:
        for clause in clauses:
            for match in re.finditer(pattern, clause):
                scored.append((_anchor_score(clause, match.start(), anchors, weights),
                               fmt(match), hit))
    return _pick(scored)


def percent_value(question: str, hits):
    """按主体锚定抽百分比。返回 (值, 来源 hit) 或 None。"""
    return _pick_across(question, hits, r'(\d+(?:\.\d+)?)\s*%', lambda m: m.group(1) + '%')


def ratio_value(question: str, hits):
    """按主体锚定抽比例。返回 (值, 来源 hit) 或 None。"""
    return _pick_across(question, hits, r'(\d+)\s*[:∶]\s*(\d+)',
                        lambda m: f'{m.group(1)}:{m.group(2)}')


def fallback_value_v2(question: str, hits):
    """统一入口：按问题类型选百分比或比例。命中返回 (值, source_ids)，否则 None。"""
    wants_percent = bool(re.search(r'%|占比|权重|百分之', question))
    wants_ratio = bool(re.search(r'比例|[:∶]', question))
    picked = None
    if wants_percent:
        picked = percent_value(question, hits)
    if picked is None and wants_ratio:
        picked = ratio_value(question, hits)
    if picked is None:
        return None
    value, hit = picked
    return value, (str(_field(hit, 'id', '')),)


__all__ = ['fallback_value_v2', 'percent_value', 'ratio_value']
