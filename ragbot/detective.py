"""检索侦探：把召回、融合、时效、重排和最终上下文拆成可解释阶段。"""
from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass, field, replace
from typing import Callable, Iterable

from .config import RRF_K, TIME_DECAY_LAMBDA
from .rerank import rerank as rerank_api
from .retrievers import Hit, expand_parent_context, expand_query, search_bm25, search_vector, time_decay
from .store import available_facets


@dataclass(frozen=True)
class DetectiveConfig:
    vector_weight: float = 0.5
    bm25_weight: float = 0.5
    rrf_k: int = RRF_K
    pool: int = 30
    top_k: int = 4
    use_time_decay: bool = False
    time_lambda: float = TIME_DECAY_LAMBDA
    use_rerank: bool = False
    expand_parent: bool = False

    def validate(self) -> None:
        if self.vector_weight < 0 or self.bm25_weight < 0:
            raise ValueError("检索权重不能为负数")
        if self.vector_weight + self.bm25_weight <= 0:
            raise ValueError("向量与 BM25 权重不能同时为 0")
        if self.rrf_k <= 0 or self.pool <= 0 or self.top_k <= 0:
            raise ValueError("RRF k、候选池和 top-k 必须大于 0")
        if self.top_k > self.pool:
            raise ValueError("最终 top-k 不能大于候选池")
        if not 0 <= self.time_lambda <= 1:
            raise ValueError("时效 λ 必须在 0~1 之间")


@dataclass
class RankingRow:
    id: str
    source: str
    section: str
    region: str
    year: int
    vector_rank: int | None = None
    bm25_rank: int | None = None
    vector_contribution: float = 0.0
    bm25_contribution: float = 0.0
    rrf_score: float = 0.0
    fused_rank: int | None = None
    time_score: float | None = None
    time_rank: int | None = None
    rerank_score: float | None = None
    rerank_rank: int | None = None
    final_rank: int | None = None


@dataclass
class DetectiveResult:
    question: str
    vector_query: str
    bm25_query: str
    filters: dict
    config: DetectiveConfig
    rows: list[RankingRow]
    final_hits: list[Hit]
    latency_ms: dict[str, float]
    errors: list[str] = field(default_factory=list)

    def export_json(self) -> bytes:
        payload = {
            "schema_version": 1,
            "kind": "retrieval_detective",
            "question": self.question,
            "query_variants": {
                "vector": self.vector_query,
                "bm25": self.bm25_query,
            },
            "filters": self.filters,
            "parameters": asdict(self.config),
            "rankings": [asdict(row) for row in self.rows],
            "final_context_ids": [hit.id for hit in self.final_hits],
            "latency_ms": self.latency_ms,
            "errors": self.errors,
        }
        return (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def analyze_rankings(
    question: str,
    vector_hits: list[Hit],
    bm25_hits: list[Hit],
    config: DetectiveConfig,
    *,
    filters: dict | None = None,
    base_year: int = 0,
    reranker: Callable[[str, list[str]], list[tuple[int, float]]] | None = None,
    parent_expander: Callable[[list[Hit], int], list[Hit]] | None = None,
    latency_ms: dict[str, float] | None = None,
) -> DetectiveResult:
    """对已经召回的两路候选做纯排序分析，便于单元测试和 UI 复盘。"""
    config.validate()
    key = lambda hit: hit.id or hit.text  # noqa: E731
    vector_by_id = {key(hit): hit for hit in vector_hits}
    bm25_by_id = {key(hit): hit for hit in bm25_hits}
    ordered_ids = list(dict.fromkeys([*vector_by_id, *bm25_by_id]))
    vector_ranks = {key(hit): index for index, hit in enumerate(vector_hits, 1)}
    bm25_ranks = {key(hit): index for index, hit in enumerate(bm25_hits, 1)}
    rows_by_id: dict[str, RankingRow] = {}
    scores: dict[str, float] = {}
    for doc_id in ordered_ids:
        hit = vector_by_id.get(doc_id) or bm25_by_id[doc_id]
        vrank = vector_ranks.get(doc_id)
        brank = bm25_ranks.get(doc_id)
        vector_part = config.vector_weight / (config.rrf_k + vrank) if vrank else 0.0
        bm25_part = config.bm25_weight / (config.rrf_k + brank) if brank else 0.0
        scores[doc_id] = vector_part + bm25_part
        rows_by_id[doc_id] = RankingRow(
            id=doc_id, source=hit.source, section=hit.section,
            region=hit.region, year=hit.year,
            vector_rank=vrank, bm25_rank=brank,
            vector_contribution=vector_part, bm25_contribution=bm25_part,
            rrf_score=scores[doc_id],
        )
    fused_ids = sorted(ordered_ids, key=lambda doc_id: (-scores[doc_id], ordered_ids.index(doc_id)))
    for rank, doc_id in enumerate(fused_ids, 1):
        rows_by_id[doc_id].fused_rank = rank

    stage_ids = list(fused_ids)
    if config.use_time_decay:
        for doc_id in stage_ids:
            row = rows_by_id[doc_id]
            row.time_score = row.rrf_score * time_decay(row.year, base_year, config.time_lambda)
        stage_ids.sort(key=lambda doc_id: (-float(rows_by_id[doc_id].time_score or 0.0), rows_by_id[doc_id].fused_rank or 0))
        for rank, doc_id in enumerate(stage_ids, 1):
            rows_by_id[doc_id].time_rank = rank

    errors: list[str] = []
    if config.use_rerank and stage_ids:
        reranker = reranker or rerank_api
        candidates = [(vector_by_id.get(doc_id) or bm25_by_id[doc_id]) for doc_id in stage_ids[:config.pool]]
        try:
            reranked = reranker(question, [hit.text for hit in candidates])
            reranked_ids = []
            for rank, (index, score) in enumerate(reranked, 1):
                doc_id = key(candidates[index])
                rows_by_id[doc_id].rerank_score = float(score)
                rows_by_id[doc_id].rerank_rank = rank
                reranked_ids.append(doc_id)
            reranked_ids.extend(doc_id for doc_id in stage_ids if doc_id not in reranked_ids)
            stage_ids = reranked_ids
        except Exception as exc:  # 重排是实验开关，失败时保留上一阶段顺序并显式记录
            errors.append(f"重排失败，已保留上一阶段顺序：{type(exc).__name__}: {exc}")

    final_ids = stage_ids[:config.top_k]
    final_hits = [replace(vector_by_id.get(doc_id) or bm25_by_id[doc_id]) for doc_id in final_ids]
    for rank, (doc_id, hit) in enumerate(zip(final_ids, final_hits), 1):
        rows_by_id[doc_id].final_rank = rank
        hit.rank = rank
        hit.score = rows_by_id[doc_id].rrf_score
        hit.score_label = "检索侦探最终排序"
    if config.expand_parent and final_hits:
        expander = parent_expander or (lambda hits, k: expand_parent_context(hits, k=k))
        final_hits = expander(final_hits, config.top_k)

    rows = sorted(rows_by_id.values(), key=lambda row: row.fused_rank or 10**9)
    return DetectiveResult(
        question=question,
        vector_query=question,
        bm25_query=expand_query(question),
        filters=filters or {},
        config=config,
        rows=rows,
        final_hits=final_hits,
        latency_ms=latency_ms or {},
        errors=errors,
    )


def run_detective(question: str, config: DetectiveConfig, **filters) -> DetectiveResult:
    """真实执行两路召回，再交给可解释排序分析。"""
    config.validate()
    started = time.perf_counter()
    t0 = time.perf_counter()
    vector_hits = search_vector(question, k=config.pool, **filters)
    vector_ms = (time.perf_counter() - t0) * 1000
    t0 = time.perf_counter()
    bm25_hits = search_bm25(question, k=config.pool, **filters)
    bm25_ms = (time.perf_counter() - t0) * 1000
    _, years = available_facets()
    result = analyze_rankings(
        question, vector_hits, bm25_hits, config,
        filters=filters, base_year=max(years) if years else 0,
        latency_ms={"vector": vector_ms, "bm25": bm25_ms},
    )
    result.latency_ms["total"] = (time.perf_counter() - started) * 1000
    return result
