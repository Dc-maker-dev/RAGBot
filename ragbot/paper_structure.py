"""行测卷面结构：精确范围内的条款抽取，不生成、推算或跨年补齐。"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Iterable
from urllib.parse import urlparse

from .store import Doc, get_all_docs
from .time_derivation import time_ranges

MISSING = "资料未提及"
SUBJECT = r"《?行政职业能力测验》?"
MODULE_NAMES = frozenset(("政治理论", "常识应用", "常识判断", "言语理解与表达",
                          "数量关系", "判断推理", "资料分析"))
TOTAL_FIELDS = {"duration": "官方总时限", "score": "官方满分", "questions": "官方总题量"}
MODULE_FIELDS = {"questions": "官方题量", "duration": "官方分配用时", "score": "官方分值"}


@dataclass(frozen=True)
class Citation:
    chunk_id: str
    source: str
    section: str
    region: str
    year: int
    source_url: str
    quote: str


@dataclass(frozen=True)
class Fact:
    value: str | None
    status: str
    citations: tuple[Citation, ...] = ()


@dataclass(frozen=True)
class ModuleRow:
    name: Fact
    questions: Fact
    duration: Fact
    score: Fact


@dataclass(frozen=True)
class PaperStructure:
    region: str
    year: int
    sources: tuple[str, ...] | None
    total: dict[str, Fact]
    modules: tuple[ModuleRow, ...]
    module_status: str
    scanned_chunks: int
    rejected_bindings: int

    def to_dict(self) -> dict:
        return asdict(self)


def official_url(value: str) -> bool:
    parsed = urlparse(value or "")
    host = (parsed.hostname or "").lower()
    return (parsed.scheme in {"https", "http"} and host.endswith(".gov.cn")
            and parsed.username is None and parsed.password is None)


def _citation(doc: Doc, quote: str) -> Citation:
    return Citation(doc.id, doc.source, doc.section, doc.region, doc.year, doc.source_url, quote)


def valid_binding(value: str, citation: Citation, docs: dict[str, Doc], *,
                  region: str, year: int, sources: tuple[str, ...] | None) -> bool:
    doc = docs.get(citation.chunk_id)
    return bool(doc and value and value in citation.quote and citation.quote in doc.text
                and (citation.region, citation.year) == (region, year)
                and (doc.region, doc.year) == (region, year)
                and (citation.source, citation.section, citation.source_url) ==
                    (doc.source, doc.section, doc.source_url)
                and official_url(citation.source_url)
                and (sources is None or doc.source in sources))


def _fact(candidates: list[tuple[str, Citation]], docs: dict[str, Doc], *,
          region: str, year: int, sources: tuple[str, ...] | None) -> tuple[Fact, int]:
    valid = [(v, c) for v, c in candidates if valid_binding(v, c, docs, region=region,
                                                         year=year, sources=sources)]
    rejected = len(candidates) - len(valid)
    if not valid:
        return Fact(None, "unverified" if rejected else "missing"), rejected
    citations = tuple(dict.fromkeys(c for _, c in valid))
    values = {v for v, _ in valid}
    if len(values) != 1:
        return Fact(None, "conflict", citations), rejected
    return Fact(valid[0][0], "available", citations), rejected


def _intro(doc: Doc) -> str:
    # 大纲例题可含“考试时限/题量”字样，不能作为卷面事实。保持原文字符不做空白拼接。
    return re.split(r"【?例题|【例\s*\d", doc.text, maxsplit=1)[0]


def _numeric_clauses(doc: Doc) -> list[tuple[str, dict[str, list[str]]]]:
    if any(word in doc.section for word in ("公安", "专业科目", "例题", "申论")):
        return []
    out = []
    for match in re.finditer(SUBJECT + r"[^。；\n]{0,140}(?:[。；]|$)", _intro(doc)):
        quote = match[0]
        # 后续科目即使没句号也不能被当作行测数值。
        body = re.split(r"《?申论|公安专业|综合知识", quote, maxsplit=1)[0]
        fields = {}
        patterns = {
            "duration": r"考试时限\s*(\d+(?:\.\d+)?\s*(?:分钟|小时))",
            "score": r"满分\s*(\d+(?:\.\d+)?\s*分)",
            "questions": r"(?:试题数量为|题量为|题量|共设|共)\s*(\d+\s*(?:道题|道|题))",
        }
        for key, pattern in patterns.items():
            found = re.findall(pattern, body)
            if found:
                fields[key] = found
        if fields:
            out.append((quote, fields))
    return out


def _module_clauses(doc: Doc) -> list[tuple[str, tuple[str, ...]]]:
    intro = _intro(doc)
    prefixes = [SUBJECT + r"(?:主要)?包括"]
    if doc.doc_type == "大纲" and "行政职业能力测验" in doc.section:
        prefixes.append(r"主要包括")
    out = []
    for prefix in prefixes:
        # 福建指南把模块清单和“客观性试题”写在同一句；只接纳这个已核验的逗号边界。
        boundary = r"(?:[。；]|，(?=该测验全部为客观性试题))"
        for match in re.finditer(prefix + r"([^。；，\n]{2,140})" + boundary, intro):
            raw = re.sub(r"等?部分$|等$", "", match[1])
            names = tuple(part.strip() for part in re.split(r"、|和|以及", raw) if part.strip())
            if names and len(names) == len(set(names)) and all(n in MODULE_NAMES for n in names):
                out.append((match[0], names))
        if out:
            break
    return list(dict.fromkeys(out))


def _module_numbers(doc: Doc, name: str) -> list[tuple[str, dict[str, list[str]]]]:
    if doc.doc_type != "大纲" or "行政职业能力测验" not in doc.section:
        return []
    out = []
    pattern = (r"(?:^|\n)(?:[（(][一二三四五六七八九十]+[）)]\s*)?" + re.escape(name)
               + r"[^。；\n]{0,100}(?:[。；]|$)")
    for match in re.finditer(pattern, _intro(doc)):
        quote = match[0].lstrip("\n")
        fields = {}
        for key, expression in {
            "questions": r"(?:题量为|题量|共设|共)\s*(\d+\s*(?:道题|道|题))",
            "duration": r"(?:考试时限|分配用时(?:为)?)\s*(\d+(?:\.\d+)?\s*(?:分钟|小时))",
            "score": r"(?:满分|分值(?:为)?)\s*(\d+(?:\.\d+)?\s*分)",
        }.items():
            found = re.findall(expression, quote)
            if found:
                fields[key] = found
        if fields:
            out.append((quote, fields))
    return out


def build_paper_structure(region: str, year: int, *, sources: Iterable[str] | None = None,
                          docs: Iterable[Doc] | None = None) -> PaperStructure:
    if not region or not isinstance(year, int) or isinstance(year, bool) or year < 2000:
        raise ValueError("必须指定单一地区和精确年度")
    scope_sources = None if sources is None else tuple(sorted(set(sources)))
    all_docs = list(get_all_docs() if docs is None else docs)
    doc_map = {d.id: d for d in all_docs}
    if len(doc_map) != len(all_docs):
        raise ValueError("片段ID重复，不能可靠绑定证据")
    scoped = sorted((d for d in all_docs if d.region == region and d.year == year
                     and d.doc_type in {"大纲", "公告", "报考指南"}
                     and (scope_sources is None or d.source in scope_sources)), key=lambda d: d.id)
    values = {key: [] for key in TOTAL_FIELDS}
    lists = []
    for doc in scoped:
        for quote, fields in _numeric_clauses(doc):
            for key, found in fields.items():
                values[key].extend((value, _citation(doc, quote)) for value in found)
        for quote, names in _module_clauses(doc):
            lists.append((names, _citation(doc, quote)))
    total, rejected = {}, 0
    for key in TOTAL_FIELDS:
        total[key], count = _fact(values[key], doc_map, region=region, year=year, sources=scope_sources)
        rejected += count
    if total["duration"].status == "missing":
        ranges = time_ranges(scoped, region=region, year=year)
        if ranges:
            citations = tuple(dict.fromkeys(_citation(doc_map[e.source_id], e.quote) for e in ranges))
            total["duration"] = Fact(None, "time_range", citations)
    valid_lists = []
    for names, citation in lists:
        if all(valid_binding(n, citation, doc_map, region=region, year=year, sources=scope_sources)
               for n in names):
            valid_lists.append((names, citation))
        else:
            rejected += 1
    module_status, modules = "missing", []
    if lists and not valid_lists:
        module_status = "unverified"
    if valid_lists:
        if len({frozenset(names) for names, _ in valid_lists}) > 1:
            module_status = "conflict"
        else:
            module_status = "available"
            for name in valid_lists[0][0]:
                evidence = tuple(dict.fromkeys(c for names, c in valid_lists if name in names))
                candidates = {key: [] for key in MODULE_FIELDS}
                for doc in scoped:
                    for quote, fields in _module_numbers(doc, name):
                        for key, found in fields.items():
                            candidates[key].extend((value, _citation(doc, quote)) for value in found)
                cells = {}
                for key in MODULE_FIELDS:
                    cells[key], count = _fact(candidates[key], doc_map, region=region,
                                             year=year, sources=scope_sources)
                    rejected += count
                modules.append(ModuleRow(Fact(name, "available", evidence), **cells))
    return PaperStructure(region, year, scope_sources, total, tuple(modules), module_status,
                          len(scoped), rejected)


def fact_text(fact: Fact) -> str:
    return fact.value if fact.status == "available" and fact.value is not None else {
        "conflict": "原文有冲突，未选值", "unverified": "证据未通过校验，未展示值",
        "time_range": "资料给的是时间段，本表不推算",
    }.get(fact.status, MISSING)


def total_rows(result: PaperStructure) -> list[dict]:
    return [{"字段": label, "官方值": fact_text(result.total[key])} for key, label in TOTAL_FIELDS.items()]


def module_rows(result: PaperStructure) -> list[dict]:
    return [{"模块": fact_text(row.name), **{label: fact_text(getattr(row, key))
             for key, label in MODULE_FIELDS.items()}} for row in result.modules]


def evidence_rows(result: PaperStructure) -> list[tuple[str, Fact]]:
    rows = [(label, result.total[key]) for key, label in TOTAL_FIELDS.items()]
    rows.extend((row.name.value or "模块", row.name) for row in result.modules)
    rows.extend((f"{row.name.value} · {label}", getattr(row, key))
                for row in result.modules for key, label in MODULE_FIELDS.items())
    return rows
