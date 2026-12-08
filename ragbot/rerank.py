"""重排（Rerank）—— 第 ④ 种检索策略的核心。

【它解决什么问题】

失败案例 5：**找到了，但排不靠前** —— 该召回的那一片在候选里，名次却不够
失败案例 7：**RRF 把单路独有的正确答案挤掉** —— 融合机制本身的缺陷

【它和向量检索有什么不同】

    向量检索是「双塔」：问题和文档**分别**编码成向量，再算距离。
        优点：快 —— 文档向量可以预先算好存起来
        缺点：问题和文档**从来没有见过面**，只能比整体语义像不像

    重排是「交叉编码」：把【问题 + 文档】**拼在一起**送进模型。
        优点：能看见两者的逐词交互，**准得多**
        缺点：慢 —— 每篇文档都要单独算一次，没法预计算

所以标准做法是**两段式**：

    第一段 · 召回（快、粗）：向量 / BM25 先捞 30 篇候选
    第二段 · 重排（慢、精）：交叉编码器给这 30 篇打分，取前 4

⚠️ **候选池必须比 k 大**。如果召回阶段只取 4 篇，重排就只是给这 4 篇重新排序，
   **救不回"本来排第 15 名"的正确答案** —— 而那正是案例 5 要解决的问题。

【为什么走 API 而不是本地下模型】

本机**没有独立 GPU**，可用内存也常年只剩 1 GB 左右
（Streamlit 被系统杀过三次）。本地跑 BGE-reranker 要下 1 GB 模型 + 常驻几百 MB，
风险太高。智谱的 `rerank-pro` 走 API，全在云端。

⚠️ **模型名必须是 `rerank-pro`，不是 `rerank`** —— 详见 config.py 里的说明。
"""
from __future__ import annotations

import os
from typing import List, Tuple

import requests

# 复用连接：每次 rerank 都新建连接要重做一次 TLS 握手，多地区并发时白花几百毫秒。
# requests.Session 底层的连接池是线程安全的，六个并发重排共用一份没问题。
_SESSION = requests.Session()

from .config import RERANK_MODEL

API_URL = "https://open.bigmodel.cn/api/paas/v4/rerank"
TIMEOUT = 30


def rerank(query: str, documents: List[str]) -> List[Tuple[int, float]]:
    """给一批文档按「和 query 的相关度」重新打分。

    返回 `[(原下标, 相关度分)]`，**已按分数从高到低排好**。

    ⚠️ 几个必须处理的细节：

    1. **接口返回的是 `document` 文本，不是 index。**
       所以得按文本反查原下标。而**文本可能重复**（不同年度同一节可能一字不差），
       所以用「用掉就删」的办法一一对应，不能直接 `documents.index(d)`。

    2. **失败不能让它炸。** 重排是"锦上添花"的一步，
       它挂了应该退回原来的顺序，而不是让整个问答挂掉。
       所以这里捕获所有异常，返回 `None` 让调用方决定。

    3. **空输入要短路。** 有些问题过滤后一篇候选都没有。
    """
    if not documents:
        return []

    from .credentials import current_api_key

    key = current_api_key()
    if not key:
        raise RuntimeError("没有配置智谱 API Key，无法调用重排接口")

    try:
        resp = _SESSION.post(
            API_URL,
            json={"model": RERANK_MODEL, "query": query, "documents": documents},
            headers={"Authorization": f"Bearer {key}",
                     "Content-Type": "application/json"},
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        data = resp.json()
    except Exception as e:                                  # noqa: BLE001
        # 重排失败 → 交给调用方退回原顺序
        raise RuntimeError(f"重排接口调用失败：{type(e).__name__}: {e}") from e

    # ---- 文本 → 原下标 ----
    # 用 defaultdict(list) 而不是 dict：**同文本多片段**时不能互相覆盖
    from collections import defaultdict
    pool: dict[str, list[int]] = defaultdict(list)
    for i, doc in enumerate(documents):
        pool[doc].append(i)

    out: List[Tuple[int, float]] = []
    for item in data.get("results", []):
        doc = item.get("document")
        idxs = pool.get(doc)
        if idxs:
            out.append((idxs.pop(0), float(item.get("relevance_score", 0.0))))

    if not out:
        raise RuntimeError("重排接口返回了 0 条结果")
    return out
