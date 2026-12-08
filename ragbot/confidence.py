# -*- coding: utf-8 -*-
"""答案置信度：让用户知道这条答案有多可靠。

为什么要有（I1，2026-11-24）：
    以前答案只有"有/没有"，用户不知道系统是"有两条原文撑着"还是"只摸到一条边"。
    拒答阈值也是写死的。这里给一个可解释的三档，并且**不引入模型**——
    只看证据条数、是否带出处、审校是否通过。

三档：
    high    审校通过 + 至少 2 条证据 + 答案带出处
    medium  审校通过，但证据只有 1 条，或答案没带出处
    low     拒答/空答案/没有证据/审校未通过
"""
from __future__ import annotations

REFUSE_MARKS = ("无法回答", "没有提到", "未提及", "资料不足", "不能确定",
                "没有明确规定", "无法确定")
CITE_MARK = "出处"


def assess(result: dict) -> dict:
    """返回 {"level": high|medium|low, "reason": ..., "evidence_n": n}。"""
    answer = (result.get("answer") or "").strip()
    evidence = result.get("evidence") or []
    verdict = result.get("verdict")
    verdict_ok = True
    if isinstance(verdict, dict):
        verdict_ok = bool(verdict.get("ok", True))
    n = len(evidence)
    if not answer:
        return {"level": "low", "reason": "空答案", "evidence_n": n}
    if any(mark in answer for mark in REFUSE_MARKS):
        return {"level": "low", "reason": "拒答或资料不足", "evidence_n": n}
    if n == 0:
        return {"level": "low", "reason": "没有证据支撑", "evidence_n": n}
    if not verdict_ok:
        return {"level": "low", "reason": "审校未通过", "evidence_n": n}
    if n >= 2 and CITE_MARK in answer:
        return {"level": "high", "reason": "至少两条证据且带出处", "evidence_n": n}
    reason = "只有一条证据" if n == 1 else "答案未标出处"
    return {"level": "medium", "reason": reason, "evidence_n": n}


def label(level: str) -> str:
    return {"high": "证据充分", "medium": "证据有限", "low": "证据不足"}.get(level, level)


__all__ = ["assess", "label"]
