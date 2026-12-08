"""检索策略擂台 —— 本项目的创新点所在。

【六种策略，分两个注册表】

    STRATEGIES       3 路 —— **界面可见**（擂台并排三列，汇报版口径）
    ALL_STRATEGIES   6 路 —— 完整版口径，实验和完整版界面用

    ① vector        纯向量   —— 把问题变成向量，找"意思最接近"的片段
                               擅长：概念性提问；短板：专有名词、编号容易漏

    ② bm25          关键词   —— 数词频，看哪些片段包含问题里的词
                               擅长：术语、法条编号；短板：不懂同义词

    ③ hybrid        混合     —— 两个都跑，用 RRF 把两边的排名合起来

    ④ rerank        重排     —— 交叉编码器精排。**但实测发现它救不了
                               地区和年度问题**（见 决策 17）

    ⑤ vector_region 向量 + 地区过滤   ┐ 这两路**不是新算法**，
    ⑥ hybrid_time   混合 + 过滤 + 时效 ┘ 是"配方" ——
       与 ①③ 是同一段代码，区别只在传不传 region。
       **单列出来是为了让过滤的贡献在擂台上可见**（计划的验收标准是"6 路并排"）。

⚠️ **别把 ④⑤⑥ 塞进 STRATEGIES** —— `app.py` 直接遍历它画列，
   塞进去擂台会变六列，而汇报版承诺的是三路。规矩见 ALL_STRATEGIES 处的注释。
"""
import time
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import List, Tuple
import threading

import jieba
from rank_bm25 import BM25Okapi

from .config import RERANK_POOL, RRF_K, SYNONYMS, TIME_DECAY_LAMBDA, TOP_K
from .rerank import rerank as _rerank_api
from .store import (Doc, available_facets, get_all_docs, get_all_docs_for,
                    get_parent_docs, get_store, get_store_for)


@dataclass
class Hit:
    """一条检索结果。"""
    text: str
    source: str          # 文件名，如「大纲_广东2026.txt」
    section: str         # 条款位置，如「三、报考条件」
    score: float
    score_label: str    # 分数含义不同，必须标出来（距离越小越好，BM25 分越大越好）
    rank: int           # 第几名，从 1 开始
    # ---- 元数据：引用时要显示「地区 + 年度」，也是过滤的依据 ----
    id: str = ""         # chunk_id，RRF 融合靠它去重
    region: str = ""
    year: int = 0
    doc_type: str = ""   # 公告 / 大纲
    authority: str = ""  # 发布机构
    source_url: str = "" # 政府原始网页（点击溯源）
    parent_id: str = ""
    matched_child_ids: tuple[str, ...] = ()


# ============================================================
# 元数据过滤 —— 本项目区别于普通 RAG 的地方
# ============================================================
def _where(region: str | None = None, year_min: int | None = None,
           year: int | None = None, sources: list | None = None):
    """拼 Chroma 的过滤条件。

    【四种过滤，各管一件事】

        region    问江苏不能引浙江（地区隔离）
        year       **我就要 2024 年的规定**（精确年度）
        year_min   **我要最新的，别给我旧的**（下限）
        sources    只看这几份资料（来源清单勾选）

    ⚠️ `year` 和 `year_min` 是**两种不同的需求**，2026-09-20 才补上 `year`：

        year_min=2025  →  2025 和 2026 都会进来（"不早于"）
        结果：问「2025 年度」时，模型取到了 2026 年度的信息，
              还把它标成《公告_2025》—— **串年度了**

        两个都给时，**`year` 优先**（精确覆盖下限）。
    """
    conds = []
    if region:
        conds.append({"region": region})
    if year:
        conds.append({"year": int(year)})
    elif year_min:
        conds.append({"year": {"$gte": int(year_min)}})
    if sources:
        conds.append({"source_file": {"$in": list(sources)}})
    if not conds:
        return None
    return conds[0] if len(conds) == 1 else {"$and": conds}


def _match(d: Doc, region: str | None, year_min: int | None,
           year: int | None, sources: list | None) -> bool:
    """BM25 用的内存过滤 —— 和 `_where()` 的语义保持一致。

    为什么 BM25 不用 `_where()`：
      Chroma 的 filter 是给向量库用的；BM25 是内存里的词频表，
      只能自己在 Python 层筛。**两边的判断条件必须一样**，不然擂台比得就不公平。
    """
    if region and d.region != region:
        return False
    if year:
        if d.year != year:
            return False
    elif year_min and not (d.year and d.year >= year_min):
        return False
    if sources and d.source not in sources:
        return False
    return True


def _hit(d: Doc, score: float, label: str, rank: int) -> Hit:
    """把库里的 Doc 转成给界面用的 Hit。"""
    return Hit(
        text=d.text,
        source=d.source,
        section=d.section,
        score=float(score),
        score_label=label,
        rank=rank,
        id=d.id,
        region=d.region,
        year=d.year,
        doc_type=d.doc_type,
        authority=d.authority,
        source_url=d.source_url,
        parent_id=d.parent_id,
        matched_child_ids=(d.id,),
    )


# ============================================================
# ① 纯向量
# ============================================================
def search_vector(question: str, k: int = TOP_K,
                  region: str | None = None, year_min: int | None = None,
                  year: int | None = None, sources: list | None = None) -> List[Hit]:
    """向量检索。返回的是 L2 距离 —— 越小越像。

    `filter=` 是 Chroma 原生支持的元数据过滤，在**向量库里就筛掉**了，
    不是取回来再过滤 —— 所以过滤后依然能取满 k 条。
    """
    pairs = get_store().similarity_search_with_score(
        question, k=k, filter=_where(region, year_min, year, sources)
    )
    hits = []
    for i, (doc, score) in enumerate(pairs):
        m = doc.metadata
        hits.append(Hit(
            text=doc.page_content,
            source=m.get("source_file") or m.get("source", "未知").split("/")[-1].split("\\")[-1],
            section=m.get("section", "-"),
            score=float(score),
            score_label="L2距离（越小越像）",
            rank=i + 1,
            id=str(m.get("chunk_id", "")),
            region=m.get("region", ""),
            year=int(m.get("year", 0) or 0),
            doc_type=m.get("doc_type") or m.get("profile", ""),
            authority=m.get("authority", ""),
            source_url=m.get("source_url", ""),
            parent_id=m.get("parent_id", ""),
            matched_child_ids=(str(m.get("chunk_id", "")),),
        ))
    return hits


# ============================================================
# ② BM25 关键词检索
# ============================================================
_BM25_LOCK = threading.Lock()   # 冷启动时多个请求会同时要索引：只让一个人建，其他人等


@lru_cache(maxsize=1)
def _build_bm25_cached():
    """建 BM25 索引。首次调用要分词 1004 条，约几秒，之后走缓存。

    分词为什么用 jieba？
      英文按空格切词就行，中文不行 —— "梯度下降"必须切成"梯度/下降"，
      否则整句被当成一个词，永远匹配不上。
    """
    docs = get_all_docs()
    corpus = [jieba.lcut(d.text) for d in docs]
    return BM25Okapi(corpus), docs


def _build_bm25():
    """对外入口：持锁再查缓存，并发下保证只建一次。

    lru_cache 不会合并并发未命中——4 个人同时问第一句，会各建一份全量索引。
    实测这能把一次问答从 15 秒拖到 300 秒，所以这里补一把锁。
    """
    with _BM25_LOCK:
        return _build_bm25_cached()


# 实验脚本里用的是 _build_bm25.cache_clear() / .cache_info()，保持可用
_build_bm25.cache_clear = _build_bm25_cached.cache_clear
_build_bm25.cache_info = _build_bm25_cached.cache_info


def expand_query(question: str) -> str:
    """把问题里的简称补成文档里的正式说法 —— **只给 BM25 用**。

    为什么 BM25 需要、向量不需要？
      BM25 是"数词频"的，只认字面。用户问「行测」，而公共文件里写的是
      「行政职业能力测验」—— 两个字毫无重叠，BM25 一路直接跑偏。
      向量是按"语义"找的，本来就懂这两个是一回事，不用帮忙
      （给它加反而可能稀释语义）。

    【实测证据 2026-09-19】
        问「行测考试时间是多长？」          纯向量 ✅ 找到 / **BM25 ❌ 全跑偏**
        问「行政职业能力测验考试时限是多少？」 纯向量 ✅ / BM25 ✅

    做法很朴素：**把简称和全称拼在一起**，让两边的词都能匹配上。
    """
    extra = [full for short, full in SYNONYMS.items()
             if short != full and short in question]
    return f"{question} {' '.join(extra)}" if extra else question


def search_bm25(question: str, k: int = TOP_K,
                region: str | None = None, year_min: int | None = None,
                year: int | None = None, sources: list | None = None) -> List[Hit]:
    """BM25 关键词检索。返回的是 BM25 分 —— 越大越像。"""
    bm25, docs = _build_bm25()
    scores = bm25.get_scores(jieba.lcut(expand_query(question)))

    # 元数据过滤：**先算分再筛**，而不是重建索引。
    # 重建索引要重新分词全量语料（几秒），太慢；
    # 而且 IDF 基于全量语料计算反而更稳定 —— 过滤只是缩小"候选范围"，不该改变词的重要性。
    pairs = [(d, s) for d, s in zip(docs, scores)
             if _match(d, region, year_min, year, sources)]
    ranked = sorted(pairs, key=lambda x: -x[1])[:k]
    return [
        _hit(d, s, "BM25分（越大越像）", i + 1)
        for i, (d, s) in enumerate(ranked)
    ]


# ============================================================
# ③ 混合检索（RRF 融合）
# ============================================================
def _rrf_fuse(
    ranked_id_lists: List[List[str]],
    k: int = RRF_K,
    weights: List[float] | None = None,
) -> List[Tuple[str, float]]:
    """Reciprocal Rank Fusion —— 把多个榜单合成一个。

    公式：每个文档的得分 = Σ 1 / (k + 它的名次)

    为什么不能直接把分数加起来？
      向量是"距离"（0.5），BM25 是"词频分"（18.3），量纲完全不同，
      直接相加等于拿厘米加公斤。RRF 只看【名次】不看【分数】，
      所以天然可比 —— 这也是为什么工业界混合检索普遍用 RRF。
    """
    if weights is None:
        weights = [1.0] * len(ranked_id_lists)
    if len(weights) != len(ranked_id_lists) or any(weight < 0 for weight in weights):
        raise ValueError("RRF 权重必须与榜单一一对应且不能为负数")
    if not any(weights):
        raise ValueError("RRF 权重不能全为 0")
    fused: dict[str, float] = {}
    for ranks, weight in zip(ranked_id_lists, weights):
        for position, doc_id in enumerate(ranks):
            fused[doc_id] = fused.get(doc_id, 0.0) + weight / (k + position + 1)
    return sorted(fused.items(), key=lambda x: -x[1])


def fuse_ranked_hits(
    vector_hits: List[Hit],
    bm25_hits: List[Hit],
    *,
    k: int = TOP_K,
    weights: tuple[float, float] = (0.5, 0.5),
    protection: str = "none",
) -> List[Hit]:
    """融合两路已排好序的结果，可选头部保护；不重新执行召回。"""
    key = lambda hit: hit.id or hit.text  # noqa: E731
    lists = [[key(hit) for hit in vector_hits], [key(hit) for hit in bm25_hits]]
    fused = _rrf_fuse(lists, weights=list(weights))
    by_key = {key(hit): hit for hit in vector_hits + bm25_hits}

    protected: list[str] = []
    if protection == "top1":
        protected = list(dict.fromkeys(ranks[0] for ranks in lists if ranks))
    elif protection == "top3_quota":
        # 最终 k 很小时无法容纳两路各 3 条；按轮次从每路 top-3 公平取满 k。
        for position in range(3):
            for ranks in lists:
                if position < len(ranks) and ranks[position] not in protected:
                    protected.append(ranks[position])
                    if len(protected) >= k:
                        break
            if len(protected) >= k:
                break
    elif protection != "none":
        raise ValueError(f"未知头部保护规则：{protection}")

    selected = protected[:k]
    selected.extend(doc_id for doc_id, _ in fused if doc_id not in selected)
    selected = selected[:k]
    scores = dict(fused)
    hits = []
    for rank, doc_id in enumerate(selected, 1):
        hit = replace(by_key[doc_id])
        hit.score = scores[doc_id]
        hit.score_label = f"加权RRF({weights[0]:g}/{weights[1]:g}, {protection})"
        hit.rank = rank
        hits.append(hit)
    return hits


def search_hybrid(question: str, k: int = TOP_K,
                  region: str | None = None, year_min: int | None = None,
                  year: int | None = None, sources: list | None = None) -> List[Hit]:
    """混合检索：向量 + BM25 各取一批候选，再用 RRF 合并。"""
    # 先各多取一些候选（k*4），给融合留出空间
    # ⚠️ **候选池要有上限**。这几层是嵌套的：
    #    rerank(pool=30) → hybrid_time(pool=4×30=120) → hybrid(pool=4×120=480)
    #    480 > 库里 431 片 → Chroma 会警告，而且白算。
    #    封顶 120 就够了：重排要的是「有得挑」，不是「越多越好」。
    pool = min(max(k * 4, 20), 120)
    vec_hits = search_vector(question, k=pool, region=region, year_min=year_min,
                             year=year, sources=sources)
    bm_hits = search_bm25(question, k=pool, region=region, year_min=year_min,
                          year=year, sources=sources)

    # 用 chunk_id 当唯一标识 —— 不用正文：正文可能重复，而且更长更费内存
    key = lambda h: h.id or h.text          # noqa: E731
    by_key = {key(h): h for h in vec_hits + bm_hits}

    fused = _rrf_fuse([[key(h) for h in vec_hits], [key(h) for h in bm_hits]])[:k]

    hits = []
    for i, (hit_key, score) in enumerate(fused):
        h = by_key.get(hit_key)
        if h is None:
            continue
        h.score = score
        h.score_label = "RRF分（越大越像）"
        h.rank = i + 1
        hits.append(h)
    return hits


# ---------------------------------------------------------------------------
# 多库检索（T4）：同样的算法，换成指定库。现有 search_* 一行不动。
# 用途：切换知识库后，检索必须绑定到那个库，不许跨库 fallback。
# ---------------------------------------------------------------------------
def _pairs_to_hits(pairs) -> List[Hit]:
    """Chroma 的 (doc, score) 结果 → Hit 列表。与 search_vector 同一套解析。"""
    hits = []
    for i, (doc, score) in enumerate(pairs):
        m = doc.metadata
        hits.append(Hit(
            text=doc.page_content,
            source=m.get("source_file") or m.get("source", "未知").split("/")[-1].split("\\")[-1],
            section=m.get("section", "-"),
            score=float(score),
            score_label="L2距离（越小越像）",
            rank=i + 1,
            id=str(m.get("chunk_id", "")),
            region=m.get("region", ""),
            year=int(m.get("year", 0) or 0),
            doc_type=m.get("doc_type") or m.get("profile", ""),
            authority=m.get("authority", ""),
            source_url=m.get("source_url", ""),
            parent_id=m.get("parent_id", ""),
            matched_child_ids=(str(m.get("chunk_id", "")),),
        ))
    return hits


def search_vector_for(kb_id: str, question: str, k: int = TOP_K,
                      region: str | None = None, year_min: int | None = None,
                      year: int | None = None, sources: list | None = None) -> List[Hit]:
    """在**指定库**里做向量检索。"""
    pairs = get_store_for(kb_id).similarity_search_with_score(
        question, k=k, filter=_where(region, year_min, year, sources)
    )
    return _pairs_to_hits(pairs)


@lru_cache(maxsize=16)
def _build_bm25_for_cached(kb_id: str):
    """为指定库建 BM25 索引（每库一份，独立缓存）。"""
    docs = get_all_docs_for(kb_id)
    corpus = [jieba.lcut(d.text) for d in docs]
    return BM25Okapi(corpus), docs


def _build_bm25_for(kb_id: str):
    with _BM25_LOCK:
        return _build_bm25_for_cached(kb_id)


def warm_bm25(kb_ids):
    """预热 BM25 索引（2026-12-06）。

    为什么要有：大库（1.8 万片）冷启动建一次索引要 **20 秒**，
    而这 20 秒会原封不动压在那个时间点提问的人身上。
    服务启动时在后台先建好，用户感知到的就是「热」的那 0.2 秒。
    """
    for kb_id in kb_ids:
        try:
            _build_bm25_for(kb_id)
        except Exception:                                  # noqa: BLE001
            continue


_build_bm25_for.cache_clear = _build_bm25_for_cached.cache_clear
_build_bm25_for.cache_info = _build_bm25_for_cached.cache_info


def search_bm25_for(kb_id: str, question: str, k: int = TOP_K,
                    region: str | None = None, year_min: int | None = None,
                    year: int | None = None, sources: list | None = None) -> List[Hit]:
    """在**指定库**里做 BM25 关键词检索。"""
    bm25, docs = _build_bm25_for(kb_id)
    scores = bm25.get_scores(jieba.lcut(expand_query(question)))
    pairs = [(d, s) for d, s in zip(docs, scores)
             if _match(d, region, year_min, year, sources)]
    ranked = sorted(pairs, key=lambda x: -x[1])[:k]
    return [
        _hit(d, s, "BM25分（越大越像）", i + 1)
        for i, (d, s) in enumerate(ranked)
    ]


def search_hybrid_for(kb_id: str, question: str, k: int = TOP_K,
                      region: str | None = None, year_min: int | None = None,
                      year: int | None = None, sources: list | None = None) -> List[Hit]:
    """在**指定库**里做混合检索（向量 + BM25 + RRF）。"""
    pool = min(max(k * 4, 20), 120)
    vec_hits = search_vector_for(kb_id, question, k=pool, region=region,
                                 year_min=year_min, year=year, sources=sources)
    bm_hits = search_bm25_for(kb_id, question, k=pool, region=region,
                              year_min=year_min, year=year, sources=sources)

    key = lambda h: h.id or h.text          # noqa: E731
    by_key = {key(h): h for h in vec_hits + bm_hits}
    fused = _rrf_fuse([[key(h) for h in vec_hits], [key(h) for h in bm_hits]])[:k]

    hits = []
    for i, (hit_key, score) in enumerate(fused):
        h = by_key.get(hit_key)
        if h is None:
            continue
        h.score = score
        h.score_label = "RRF分（越大越像）"
        h.rank = i + 1
        hits.append(h)
    return hits


def expand_parent_context(hits: List[Hit], k: int = TOP_K) -> List[Hit]:
    """按 child 命中顺序聚合父章节；匹配 ID 与生成上下文分开保存。"""
    parents = get_parent_docs()
    expanded: list[Hit] = []
    positions: dict[str, int] = {}
    for child in hits:
        if not child.parent_id:
            raise ValueError(f"子片段 {child.id or '<unknown>'} 缺少 parent_id，请重建向量库")
        parent = parents.get(child.parent_id)
        if parent is None:
            raise KeyError(f"找不到父章节：{child.parent_id}")
        if child.parent_id in positions:
            index = positions[child.parent_id]
            current = expanded[index]
            expanded[index] = replace(
                current,
                matched_child_ids=tuple(dict.fromkeys((*current.matched_child_ids, child.id))),
            )
            continue
        positions[child.parent_id] = len(expanded)
        expanded.append(
            replace(
                child,
                text=parent.text,
                source=parent.source,
                section=parent.section,
                region=parent.region,
                year=parent.year,
                doc_type=parent.doc_type,
                authority=parent.authority,
                source_url=parent.source_url,
                score_label=child.score_label + " → 父章节",
                matched_child_ids=(child.id,),
            )
        )
        if len(expanded) >= k:
            break
    for rank, hit in enumerate(expanded, 1):
        hit.rank = rank
    return expanded


def search_parent(question: str, k: int = TOP_K,
                  region: str | None = None, year_min: int | None = None,
                  year: int | None = None, sources: list | None = None) -> List[Hit]:
    """用 child 做混合召回，再把去重后的父章节交给生成层。"""
    pool = min(max(k * 4, 20), 120)
    child_hits = search_hybrid(
        question, k=pool, region=region, year_min=year_min, year=year, sources=sources
    )
    return expand_parent_context(child_hits, k=k)


# ============================================================
# 第 ④ 种策略：混合召回 + 重排（Rerank）
# ============================================================
# 【为什么要有它】
#
# 失败案例 5：**找到了但排不靠前** —— 正确答案在候选里，名次不够
# 失败案例 7：**RRF 把单路独有的正确答案挤掉** —— 融合机制本身的偏向
#
# 前三种策略都只在"召回"层面做文章，**没有一个能修正排序**。
# 重排是第一个真正针对"排序"的机制。
#
# 【为什么是"两段式"】
#
# 重排很慢（每篇文档都要单独过一次模型，没法预计算），
# 所以不能拿它直接扫全库。标准做法是：
#
#     召回段（快、粗）：向量+BM25 取 30 篇候选
#     重排段（慢、精）：这 30 篇打分，取前 4
#
# ⚠️ **候选池必须比 k 大得多。**
#    只取 4 篇再重排 = 只是给这 4 篇换个顺序，
#    **救不回"本来排第 15 名"的正确答案** —— 而那正是案例 5 要治的病。
# ============================================================

def search_rerank(question: str, k: int = TOP_K,
                  region: str | None = None, year_min: int | None = None,
                  year: int | None = None, sources: list | None = None,
                  pool: int = RERANK_POOL, base: str = "hybrid",
                  lam: float | None = None) -> List[Hit]:
    """混合召回 → 重排 → 取前 k。

    `base` 决定**用哪一路来召回候选**：
        "hybrid"      普通混合（默认）
        "hybrid_time" 混合 + 元数据过滤 + 时效加权

    ⚠️ **`base="hybrid_time"` 有个需要注意的地方**：
       时效加权是先按年份降权排序，**然后**重排又按语义相关性重排 ——
       **后者会把前者的效果抵消掉一大半**（重排模型不知道"年份"这回事）。

       所以「C + Rerank」这一组**年度命中率很可能不升反降**。
       这不是 bug，是个值得测出来的现象 —— **见实验三 D 组。**

    重排接口挂了就**退回原来的顺序**，不让问答整个挂掉。
    """
    if base == "hybrid_time":
        cands = search_hybrid_time(question, k=pool, region=region,
                                   year_min=year_min, year=year,
                                   sources=sources, lam=lam)
    else:
        cands = search_hybrid(question, k=pool, region=region, year_min=year_min,
                              year=year, sources=sources)
    if not cands:
        return []

    try:
        # 接口按「文本」返回，不按下标 —— 见 rerank.py 里的说明
        ranked = _rerank_api(question, [h.text for h in cands])
        hits = []
        for i, (idx, score) in enumerate(ranked[:k], 1):
            h = cands[idx]
            h.score = score
            h.score_label = "重排分（越大越相关）"
            h.rank = i
            hits.append(h)
        return hits
    except Exception as e:                                  # noqa: BLE001
        # ⚠️ 重排是"锦上添花"的一步，失败必须降级而不是崩
        for i, h in enumerate(cands[:k], 1):
            h.rank = i
            h.score_label = f"RRF分（重排失败，已降级：{type(e).__name__}）"
        return cands[:k]


# ============================================================
# 时效加权 —— 不是"第 4 种策略"，是**混合检索的后处理**
# ============================================================
# 为什么不做成独立策略？
#   它不改变"怎么找"，只改变"找到之后怎么排" ——
#   本质上和术语映射是一类东西（对检索的增强，不是新的检索方式）。
#   而且独立的第 4 列会让界面多一格，汇报口径对不上。
#
# 它和 year_min 硬过滤的区别：
#   year_min：一刀切，旧的直接不看 —— 万一某条信息只在旧文档里有，就丢了
#   时效加权：软处理，旧的降权但**不删除** —— 更细腻
# ============================================================

def time_decay(doc_year: int, base_year: int, lam: float = TIME_DECAY_LAMBDA) -> float:
    """越旧衰减越多。

    λ = 0    完全不衰减（等于原样）
    λ = 1.0  差一年就衰减到 0
    λ 越大越偏好新文档。
    """
    gap = max(0, base_year - doc_year)
    return max(0.0, 1.0 - lam * gap)


def search_hybrid_time(question: str, k: int = TOP_K,
                       region: str | None = None, year_min: int | None = None,
                       year: int | None = None, sources: list | None = None,
                       lam: float | None = None) -> List[Hit]:
    """混合检索 + 时效加权。

    做法：先按正常的混合检索取一批候选，**再按文档新旧乘一个衰减系数**，
    最后重新排序。所以旧的片段不会消失，只是往后排。
    """
    lam = TIME_DECAY_LAMBDA if lam is None else lam

    # 多取一些候选，给"衰减后重排"留出空间
    # ⚠️ **候选池要有上限**。这几层是嵌套的：
    #    rerank(pool=30) → hybrid_time(pool=4×30=120) → hybrid(pool=4×120=480)
    #    480 > 库里 431 片 → Chroma 会警告，而且白算。
    #    封顶 120 就够了：重排要的是「有得挑」，不是「越多越好」。
    pool = min(max(k * 4, 20), 120)
    hits = search_hybrid(question, k=pool, region=region, year_min=year_min,
                         year=year, sources=sources)

    _, years = available_facets()
    base = max(years) if years else 0

    for h in hits:
        h.score = h.score * time_decay(h.year, base, lam)
        h.score_label = f"RRF分×时效衰减(λ={lam})"
    hits.sort(key=lambda h: -h.score)
    for i, h in enumerate(hits, 1):
        h.rank = i
    return hits[:k]


# ============================================================
# 第 ⑤⑥ 种策略：不是新算法，是**配方**
# ============================================================
# 【先说清楚：它们和 ①③ 的区别是什么】
#
#   计划里 ④⑤⑥ 并列，但**只有 ④ 是新算法**：
#
#     ④ Rerank                    → 真的换了一套打分机制（交叉编码器）
#     ⑤ 向量 + 地区过滤            → 实现要点原文就是「filter={"region": r}」
#     ⑥ 混合 + 地区过滤 + 时效加权  → 「过滤 + 分数衰减」
#
#   ⑤ 和 ① 是**同一段代码**，⑥ 和 ③+时效 也是。区别只在**传不传 region**。
#
# 【那为什么还要单列成「策略」】
#
#   因为**擂台的验收标准是「6 路并排」** —— 要能在同一屏上，
#   **把「不带过滤」和「带过滤」的差别直接摆出来看**。
#   如果只按参数区分，界面上就只有一个会变的侧边栏，
#   看不出"过滤到底贡献了什么"。
#
#   **所以：它们逻辑上重复，表达上不重复。** 这是刻意的。
#
# ⚠️ **这两路必须配合 `NEEDS_FILTER` 使用** ——
#    擂台要把 region 只传给它俩，传给别人就重复了。
# ============================================================

def search_vector_region(question: str, k: int = TOP_K,
                         region: str | None = None, year_min: int | None = None,
                         year: int | None = None, sources: list | None = None) -> List[Hit]:
    """⑤ 向量检索 + 元数据过滤 —— **本项目的主线**。

    和 ① 是同一段代码。单列出来，是为了让过滤的贡献**在擂台上可见**。
    """
    return search_vector(question, k=k, region=region, year_min=year_min,
                         year=year, sources=sources)


def search_hybrid_time_region(question: str, k: int = TOP_K,
                              region: str | None = None, year_min: int | None = None,
                              year: int | None = None, sources: list | None = None,
                              lam: float | None = None) -> List[Hit]:
    """⑥ 混合 + 元数据过滤 + 时效加权 —— **计划里预期最优的那一路**。

    ⚠️ 实验二已经证明：这一路的地区命中率 100%、年度命中率 100%。
       所以「预期最优」这个判断**已经被验证了**。
    """
    return search_hybrid_time(question, k=k, region=region, year_min=year_min,
                              year=year, sources=sources, lam=lam)


def search_rerank_on_time(question: str, k: int = TOP_K,
                          region: str | None = None, year_min: int | None = None,
                          year: int | None = None, sources: list | None = None,
                          lam: float | None = None) -> List[Hit]:
    """④′ 在 ⑥ 的基础上再重排 —— **实验三 D 组的配置**。

    ⚠️ 这一路**预期会有一个反直觉的结果**：
       ⑥ 先按年份降权排序，④′ 又按语义相关性重排 ——
       **后者会把前者的效果抵消一大半**（重排模型不知道"年份"）。
       所以这一路的**年度命中率很可能比 ⑥ 低**。

       **这不是 bug，是「重排和元数据约束会互相打架」的直接证据。**
       留着它，就是为了把这件事测出来。
    """
    return search_rerank(question, k=k, region=region, year_min=year_min,
                         year=year, sources=sources, base="hybrid_time", lam=lam)


# ============================================================
# 统一入口 —— 界面只调这个函数
# ============================================================
STRATEGIES = {
    "vector": ("① 纯向量", search_vector),
    "bm25": ("② BM25 关键词", search_bm25),
    "hybrid": ("③ 混合 (RRF)", search_hybrid),
}

# ⚠️ **两个注册表的区别，不要合并**（双轨纪律）
#
#     STRATEGIES      3 路 —— **界面看得见的**（擂台并排三列）
#     ALL_STRATEGIES  6 路 —— **完整版口径**，只给实验和完整版界面用
#
# 为什么：`app.py` 是直接遍历 STRATEGIES 画列的。
#   把 ④⑤⑥ 塞进 STRATEGIES，擂台就会变成六列 ——
#   而汇报版承诺的是「三路策略」，多出来的列会当场穿帮。
#
#   所以：**界面用 STRATEGIES，实验和完整版用 ALL_STRATEGIES。**
#   第 ⑦ 种（查询改写）加进来时照这个规矩办。
ALL_STRATEGIES = {
    **STRATEGIES,
    "rerank":        ("④ 混合 + 重排", search_rerank),
    "vector_region": ("⑤ 向量 + 地区过滤", search_vector_region),
    "hybrid_time":   ("⑥ 混合 + 过滤 + 时效", search_hybrid_time_region),
    "rerank_time":   ("④′ ⑥ + 重排（D 组）", search_rerank_on_time),
    "parent":        ("父子检索（child 召回 → parent 上下文）", search_parent),
}

# 哪几路**需要**把 region 传给它们（其余几路传了就等于 ⑤⑥，对比就没意义了）
# ⚠️ 这是上一条注释说的「配合使用」——别单独用 ALL_STRATEGIES。
NEEDS_FILTER = {"vector_region", "hybrid_time", "rerank_time"}


def retrieve(strategy: str, question: str, k: int = TOP_K,
             region: str | None = None, year_min: int | None = None,
             year: int | None = None, sources: list | None = None) -> Tuple[List[Hit], float]:
    """按策略检索。返回 (结果列表, 耗时秒数)。

    【四种元数据过滤】

        region     地区     「问江苏不能引浙江」
        year       **精确年度**「我就要 2024 年的规定」
        year_min   年度下限  「我要最新的，别给我旧的」
        sources    来源清单  「只看这几份资料」

    ⚠️ `year` 和 `year_min` 是**两种不同的需求**。
       两个都给时 `year` 优先（见 `_where()` 的说明）。
    """
    if strategy not in ALL_STRATEGIES:
        raise ValueError(f"未知策略：{strategy}，可选 {list(ALL_STRATEGIES)}")

    _, fn = ALL_STRATEGIES[strategy]
    start = time.perf_counter()
    hits = fn(question, k=k, region=region, year_min=year_min,
              year=year, sources=sources)
    elapsed = time.perf_counter() - start
    return hits, elapsed
