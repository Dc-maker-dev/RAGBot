"""受约束 Multi-Query 研究入口；未注册到默认检索或界面。"""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import replace

from .llm import chat_once
from .retrievers import Hit, _rrf_fuse, fuse_ranked_hits, search_bm25, search_vector
from .router import REGION_ALIASES, route_question

MAX_REWRITES = 2
POOL = 20
FINAL_K = 4
OVERLAP_THRESHOLD = 2

# 不把“考试时间”（也可能指日期）笼统等同于“时限”。
EQUIVALENTS = {
    "行政职业能力测验": "行测", "应届毕业生": "应届生",
    "考试大纲": "大纲", "考纲": "大纲",
    "国家公务员考试": "国考", "招考职位表": "职位表",
    "考试时间是多长": "考试时限", "考多长时间": "考试时限",
    "考试时长": "考试时限", "考多久": "考试时限",
    "有什么区别": "区别", "有什么差异": "区别", "差异": "区别",
    "差别": "区别", "有何": "什么", "有哪些": "哪些",
    "多少个": "几", "几个": "几",
    **{alias: name for alias, name in REGION_ALIASES.items() if alias != name},
}
CRITICAL = (
    "报考指南", "公告", "大纲", "职位表", "通知", "实施方案",
    "应届生", "硕士", "博士", "研究生", "本科", "最高学历", "人民警察",
    "公安", "基层", "村", "社区", "特殊", "一般", "主要", "完整", "全部",
    "放宽", "以上", "以下", "以内", "不得", "不能", "不是", "不", "非",
    "未", "仅", "只", "至少", "最多", "分别", "各自", "相比", "比",
    "高", "低", "长", "短", "多", "少", "一样", "不同", "区别", "差",
    "最新", "今年", "明年", "去年", "现在", "目前", "之前", "之后",
    "截至", "近", "历年", "逐年", "省考", "国考",
)
NUMBERS = re.compile(r"\d+(?:\.\d+)?|[零〇一二三四五六七八九十百千万两]+(?=\s*(?:年|月|日|岁|周岁|分钟|分|题|套|类|个|倍|%))")
REWRITE_SYSTEM = """你只改写检索问题，不回答、不生成政策或假想文件。
输出严格JSON对象 {"queries":["问题1","问题2"]}，最多两条，不用代码围栏。
原问题另一路保留；只输出不同的新问句。地区及顺序、年份、数字、国考/省考层级必须保留。
文种、适用对象、否定、比较方向、时间条件不得添加或删减；不要猜缺失的年度和地区。
仅使用用户给出的等价词表替换简称或提问形式，可以调整不影响关系的语序。
不要同义扩展其他实词；如果无法安全改写，输出 {"queries":[]}。"""


def canonical(text: str) -> str:
    pattern = "|".join(re.escape(s) for s in sorted(EQUIVALENTS, key=len, reverse=True))
    return re.sub(pattern, lambda m: EQUIVALENTS[m[0]], text)


def content_signature(text: str) -> Counter:
    # 只去除固定问句助词；否定/条件检查发生在去除之前。
    text = re.sub(r"请问|请告诉我|的|吗|呢|是", "", canonical(text))
    return Counter(re.findall(r"[\u4e00-\u9fffA-Za-z0-9]", text))


def critical_signature(text: str) -> list[str]:
    pattern = "|".join(re.escape(s) for s in sorted(CRITICAL, key=len, reverse=True))
    return re.findall(pattern, canonical(text))


def validate_rewrite(original: str, query: str) -> str | None:
    """返回拒绝原因；None仅表示通过保守词法门禁，不是语义等价证明。"""
    if not query.strip():
        return "empty"
    if len(query) > max(240, len(original) * 2):
        return "too_long"
    old, new = canonical(original), canonical(query)
    a, b = route_question(old, ()), route_question(new, ())
    if a.regions != b.regions:
        return "region_or_order"
    if a.years != b.years:
        return "years"
    if NUMBERS.findall(old) != NUMBERS.findall(new):
        return "numbers_or_order"
    if a.exam_level != b.exam_level:
        return "exam_level"
    if critical_signature(old) != critical_signature(new):
        return "conditions_or_order"
    if content_signature(old) != content_signature(new):
        return "content_changed"
    return None


def parse_rewrites(original: str, raw: str) -> dict:
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError):
        return {"queries": [original], "rejected": [{"query": None, "reason": "invalid_json"}]}
    if (not isinstance(obj, dict) or set(obj) != {"queries"}
            or not isinstance(obj["queries"], list) or len(obj["queries"]) > MAX_REWRITES
            or any(not isinstance(q, str) for q in obj["queries"])):
        return {"queries": [original], "rejected": [{"query": None, "reason": "invalid_schema"}]}
    queries, rejected = [original], []
    # 去重保留原文词序；不能用字符多重集去重，否则合法语序变体也全被删掉。
    key = lambda q: re.sub(r"[\s，。？！、,.?!]", "", q)
    seen = {key(original)}
    for text in obj["queries"]:
        query = text.strip()
        reason = validate_rewrite(original, query)
        if reason is None and key(query) in seen:
            reason = "duplicate"
        if reason:
            rejected.append({"query": query, "reason": reason})
        else:
            queries.append(query)
            seen.add(key(query))
    return {"queries": queries, "rejected": rejected}


def rewrite_messages(question: str) -> list[dict]:
    return [
        {"role": "system", "content": REWRITE_SYSTEM},
        {"role": "user", "content": json.dumps({
            "question": question, "equivalents": EQUIVALENTS,
        }, ensure_ascii=False)},
    ]


def low_confidence(vector_hits: list[Hit], bm25_hits: list[Hit]) -> bool:
    return len({h.id for h in vector_hits[:FINAL_K]} &
               {h.id for h in bm25_hits[:FINAL_K]}) < OVERLAP_THRESHOLD


def query_candidates(question: str, filters: dict) -> tuple[list[Hit], list[Hit]]:
    return (search_vector(question, k=POOL, **filters),
            search_bm25(question, k=POOL, **filters))


def query_ranking(vector_hits: list[Hit], bm25_hits: list[Hit]) -> list[Hit]:
    return fuse_ranked_hits(vector_hits, bm25_hits, k=POOL)


def fuse_queries(rankings: list[list[Hit]]) -> list[Hit]:
    if not rankings:
        return []
    if len(rankings) == 1:
        return [replace(h) for h in rankings[0][:FINAL_K]]
    by_id = {h.id: h for hits in rankings for h in hits}
    fused = _rrf_fuse([[h.id for h in hits] for hits in rankings])[:FINAL_K]
    return [replace(by_id[doc_id], score=score, score_label="Multi-Query RRF", rank=i)
            for i, (doc_id, score) in enumerate(fused, 1)]


def search_constrained(question: str, *, filters: dict | None = None) -> tuple[list[Hit], dict]:
    """独立研究入口。批量评测另做阶段缓存，默认链路不会调用这里。"""
    filters = dict(filters or {})
    vec, bm = query_candidates(question, filters)
    rankings = [query_ranking(vec, bm)]
    trace = {"triggered": low_confidence(vec, bm), "queries": [question],
             "rejected": [], "api_error": None, "filters": filters}
    if trace["triggered"]:
        try:
            raw = chat_once(rewrite_messages(question))
            trace.update(parse_rewrites(question, raw))
            trace["raw"] = raw
            for query in trace["queries"][1:]:
                v, b = query_candidates(query, filters)
                rankings.append(query_ranking(v, b))
        except Exception as exc:
            # 不保存异常正文，避免第三方SDK错误带出请求头或密钥。
            trace["api_error"] = type(exc).__name__
            rankings = rankings[:1]
    return fuse_queries(rankings), trace
