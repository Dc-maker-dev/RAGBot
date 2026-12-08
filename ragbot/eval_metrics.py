# -*- coding: utf-8 -*-
"""评测口径（E4）：macro-F1、每类召回，以及「拒答类错误更贵」的加权分。

为什么单列（2026-11-24）：
    absent_check（是否存在/该不该拒答）判错，用户会得到"系统说有"但其实没有的答案，
    代价远高于把 single_qa 判成 compare。普通 accuracy 把两类错误等同看待，
    会把"拒答类烂"的系统评得和"只是分不清对比题"一样好。
"""
from __future__ import annotations

from collections import Counter

DEFAULT_COST = {"absent_check": 3.0, "compare": 2.0}


def _per_class(gold, pred, labels):
    out = {}
    for label in labels:
        tp = sum(1 for g, p in zip(gold, pred) if g == label and p == label)
        fp = sum(1 for g, p in zip(gold, pred) if g != label and p == label)
        fn = sum(1 for g, p in zip(gold, pred) if g == label and p != label)
        precision = tp / (tp + fp) if tp + fp else 0.0
        recall = tp / (tp + fn) if tp + fn else 0.0
        f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
        out[label] = {"n": tp + fn, "precision": round(precision, 4),
                      "recall": round(recall, 4), "f1": round(f1, 4)}
    return out


def summarize(gold, pred, *, cost=None) -> dict:
    """返回 accuracy / macro_f1 / 分类别 / 代价加权分。

    cost 形如 {"absent_check": 3.0}；没列出的类按 1.0。
    weighted_accuracy = 1 - 加权错误率，权重按金标类别取。
    """
    if len(gold) != len(pred):
        raise ValueError("gold 与 pred 长度不一致")
    labels = sorted(set(gold) | set(pred))
    per = _per_class(gold, pred, labels)
    correct = sum(1 for g, p in zip(gold, pred) if g == p)
    macro_f1 = sum(v["f1"] for v in per.values()) / len(per) if per else 0.0
    weights = {**DEFAULT_COST, **(cost or {})}
    total_weight = sum(weights.get(g, 1.0) for g in gold) or 1.0
    error_weight = sum(weights.get(g, 1.0) for g, p in zip(gold, pred) if g != p)
    confusions = Counter((g, p) for g, p in zip(gold, pred) if g != p)
    return {
        "n": len(gold),
        "accuracy": round(correct / len(gold), 4) if gold else 0.0,
        "macro_f1": round(macro_f1, 4),
        "per_class": per,
        "weighted_accuracy": round(1 - error_weight / total_weight, 4),
        "top_confusions": [{"gold": g, "pred": p, "n": n}
                           for (g, p), n in confusions.most_common(5)],
    }


__all__ = ["summarize", "DEFAULT_COST"]
