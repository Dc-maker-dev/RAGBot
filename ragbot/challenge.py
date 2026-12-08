"""官方例题挑战的数据、判分与实验六结果读取。"""
from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from ragbot.config import EXAM_SAMPLES_DIR, PROJECT_ROOT
from ragbot.retrievers import Hit, retrieve


STRATEGIES = (
    "vector", "bm25", "hybrid", "rerank",
    "vector_region", "hybrid_time", "rerank_time",
)
STRATEGY_LABELS = {
    "vector": "向量",
    "bm25": "BM25",
    "hybrid": "等权 RRF",
    "rerank": "重排",
    "vector_region": "向量 + 范围过滤",
    "hybrid_time": "混合 + 过滤 + 时效",
    "rerank_time": "重排 + 过滤 + 时效",
}
MODULES = ("政治理论", "常识应用", "言语理解与表达", "数量关系", "判断推理", "资料分析")
GOLD_FILE = EXAM_SAMPLES_DIR / "gold_v1.json"
EXPERIMENT_CACHE = PROJECT_ROOT / "experiments" / "results" / ".cache_official_examples_v1.jsonl"


@dataclass(frozen=True)
class ChallengeData:
    samples: tuple[dict, ...]
    gold_by_id: dict[str, dict]
    experiment_rows: tuple[dict, ...]


@dataclass(frozen=True)
class AttemptGrade:
    answer_correct: bool
    module_correct: bool

    @property
    def correct(self) -> bool:
        return self.answer_correct and self.module_correct


@dataclass(frozen=True)
class LookupResult:
    hits: tuple[Hit, ...]
    elapsed_ms: float
    target_rank: int | None


def _load_all_samples() -> dict[str, dict]:
    samples: dict[str, dict] = {}
    for path in sorted(EXAM_SAMPLES_DIR.glob("广东_*_大纲.json")):
        for item in json.loads(path.read_text(encoding="utf-8")):
            samples[item["sample_id"]] = item
    return samples


def _load_experiment_rows(path: Path = EXPERIMENT_CACHE) -> tuple[dict, ...]:
    rows = []
    for line_no, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"实验六缓存第 {line_no} 行不是合法 JSON") from exc
    return tuple(rows)


def load_challenge_data() -> ChallengeData:
    """只开放首次实验前冻结并人工核验的 15 道题。"""
    gold = json.loads(GOLD_FILE.read_text(encoding="utf-8"))
    if gold.get("status") != "frozen_before_experiment":
        raise ValueError("官方例题金标未处于 frozen_before_experiment 状态")
    gold_rows = gold.get("samples", [])
    if len(gold_rows) < 15 or any(row.get("review_status") != "verified" for row in gold_rows):
        raise ValueError("官方例题金标不足 15 道或包含未核验条目")

    all_samples = _load_all_samples()
    samples = []
    for row in gold_rows:
        sample_id = row["sample_id"]
        if sample_id not in all_samples:
            raise ValueError(f"金标例题不存在：{sample_id}")
        sample = all_samples[sample_id]
        if "EMBED " in sample["stem"] or "答案：" in sample["stem"]:
            raise ValueError(f"例题题干包含图形占位或答案：{sample_id}")
        samples.append(sample)

    experiment_rows = _load_experiment_rows()
    expected = {(sample["sample_id"], strategy) for sample in samples for strategy in STRATEGIES}
    actual = {(row.get("sample_id"), row.get("strategy")) for row in experiment_rows}
    missing = expected - actual
    if missing:
        raise ValueError(f"实验六缓存缺少 {len(missing)} 条冻结结果")
    return ChallengeData(tuple(samples), {row["sample_id"]: row for row in gold_rows}, experiment_rows)


def normalize_answer(value: str) -> str:
    """统一大小写、空白和分隔符；单道多选按字母集合比较。"""
    value = value.strip().upper()
    value = re.sub(r"\s+", "", value)
    value = value.replace("，", ";").replace(",", ";").replace("；", ";")
    value = re.sub(r"[。.]$", "", value)
    if ";" not in value and re.fullmatch(r"[A-Z]+", value):
        value = "".join(sorted(value))
    return value


def grade_attempt(sample: dict, answer: str, module: str) -> AttemptGrade:
    return AttemptGrade(
        answer_correct=normalize_answer(answer) == normalize_answer(sample["official_answer"]),
        module_correct=module == sample["module"],
    )


def pick_next_sample_id(
    sample_ids: Iterable[str], previous_id: str | None = None, *, rng: random.Random | None = None,
) -> str:
    choices = list(sample_ids)
    if not choices:
        raise ValueError("没有可用的官方例题")
    if len(choices) > 1 and previous_id in choices:
        choices.remove(previous_id)
    return (rng or random.SystemRandom()).choice(choices)


def rank_rows_for_sample(data: ChallengeData, sample_id: str) -> list[dict]:
    by_strategy = {
        row["strategy"]: row
        for row in data.experiment_rows
        if row.get("sample_id") == sample_id
    }
    return [
        {
            "策略": STRATEGY_LABELS[strategy],
            "首次正确条款名次": by_strategy[strategy].get("target_rank") or "未进 Top-5",
            "RR": round(float(by_strategy[strategy].get("reciprocal_rank", 0.0)), 3),
            "耗时(ms)": round(float(by_strategy[strategy].get("elapsed_ms", 0.0))),
        }
        for strategy in STRATEGIES
    ]


def strategy_mrr(data: ChallengeData) -> dict[str, float]:
    result = {}
    for strategy in STRATEGIES:
        values = [
            float(row.get("reciprocal_rank", 0.0))
            for row in data.experiment_rows
            if row.get("strategy") == strategy
        ]
        result[strategy] = sum(values) / len(values) if values else 0.0
    return result


def reverse_lookup(sample: dict, gold_row: dict) -> LookupResult:
    """只以题干查询；选项、答案和解析绝不进入检索。"""
    hits, elapsed = retrieve(
        "hybrid_time",
        sample["stem"],
        k=5,
        region=sample["region"],
        year=sample["year"],
        sources=[sample["source_file"]],
    )
    targets = set(gold_row["target_chunk_ids"])
    target_rank = next((index for index, hit in enumerate(hits, 1) if hit.id in targets), None)
    return LookupResult(tuple(hits), elapsed * 1000, target_rank)
