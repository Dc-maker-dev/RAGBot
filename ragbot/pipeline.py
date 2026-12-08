# -*- coding: utf-8 -*-
"""一次问答的完整链路（方案 T8 / A8）。

手机端只发一次请求，后端在这里把「检索 → 拼上下文 → 生成」串完，返回一个
JSON 友好的 dict。设计上遵守两条纪律：

1. **模块级不发起任何网络调用。** 检索器、生成器、向量库都只在函数体里
   懒加载；import 本模块不会碰 Zhipu / Chroma / 网络。
2. **真实实现可注入。** `ask(..., retriever=..., generator=...)` 与
   `warmup(..., store_opener=..., ...)` 的默认值才是现有模块；测试传 fake
   就能完全离线跑。

分级调度（方案 §5.4）：本函数对应 **L1**（简单事实题：
意图/规则 → 检索 → 写作）。返回的 `route` 会标明实际走的检索配方，
例如 ``L1:hybrid+rerank``。L2/L3 的并行多路检索、审校不在本模块。

并行（方案 §2.3）：这里只做串行的一问一答链路；`warmup()` 的作用是把
BM25、向量库、embedding 连接等一次性开销挪到服务启动时，避免首个请求变慢。
"""
from __future__ import annotations

import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Callable, Iterable

from .contracts import Evidence

__all__ = ["ask", "warmup", "WARMUP_QUERY", "DEFAULT_KB", "DEFAULT_K"]

#: 预热用的假查询。与 app.py 的预热保持一致，只求走通链路，不求检索质量。
WARMUP_QUERY = "预热"

#: 默认检索深度。app.py 的产品口径也是 12（见 RETRIEVAL_K），
#: 这里显式写成参数默认值，不改动被冻结的 config.TOP_K。
DEFAULT_K = 12

#: kb_id=None 时返回给调用方的稳定标识（手机端可以原样回传）。
DEFAULT_KB = "default"

# 问答 Prompt 的口径与 app.py 的 QA_SYSTEM 对齐：政策文本容错率为零，
# 所以要求逐字照抄、资料不足就拒答、末尾标出处。这里不复用 app.py ——
# 那会拉起 Streamlit；pipeline 要能被脚本和测试直接 import。
_QA_SYSTEM = """你是公务员考试资料检索助手。请严格依据下面的【参考资料】回答用户问题。

硬性要求：
1. 只用参考资料里的信息；资料不足以回答时，直接回答"根据现有资料，我无法回答这个问题"，
   不要猜测、不要硬答。
2. 数字、时限、题量、报考条件必须逐字照抄，不得改写、不得推算、不得四舍五入。
3. 回答末尾必须标注出处，格式：【出处：《文件名》· 发布机构 · 年度】。
4. 不同年度的资料冲突时，以年度最新的为准，并说明采用了哪一年。
5. 不要评价政策，不要给主观建议。

【参考资料】
{context}
"""

# 非政策库（法规/技术/教材/文学/表格）不能用行测那一套措辞：实测会把
# 「养老服务合同保证金上限」「Path.unlink 是否支持 missing_ok」判成"我无法回答"。
_QA_SYSTEM_GENERIC = """你是资料检索助手。请严格依据下面的【参考资料】回答用户问题。

硬性要求：
1. 只用参考资料里的信息；资料确实不足时，直接回答"根据现有资料，我无法回答这个问题"，
   不要猜测、不要用资料以外的常识补全。
2. 数字、时限、参数、条文必须照抄原文，不得改写、不得推算、不得四舍五入。
3. 回答末尾必须标注出处，格式：【出处：《文件名》· 年度】。

【参考资料】
{context}
"""


# 回答风格档位（T6）。只做预设档，不做"用户自由写 prompt"——那会让评测失去可比性。
STYLE_DIRECTIVES: dict[str, str] = {
    "brief": "【回答风格·简洁】只给结论和出处，总长度不超过 80 字，不要分点展开。",
    "detailed": "【回答风格·详细】先给一句结论，再分条列出关键信息；每条一句话，最多 5 条。",
    "cited": "【回答风格·带出处】每一条结论后面紧跟对应的参考资料序号，格式如【1】；"
             "整段末尾仍按原要求标注出处。",
}


def style_directive(style: str = "") -> str:
    """把风格档位翻译成追加在系统提示词尾部的一句话；未知档位不加任何东西。"""
    return STYLE_DIRECTIVES.get((style or "").strip().lower(), "")


@lru_cache(maxsize=16)
def _profile_prompt(rel_path: str) -> str:
    """读 profile 里声明的提示词文件；文件不存在或没有 {context} 占位就返回空。"""
    path = Path(__file__).resolve().parents[1] / rel_path
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError:
        return ""
    return text if "{context}" in text else ""


def system_template_for(profile: str = "") -> str:
    """按库的类型选提示词。

    2026-11-29（T6）：profile 里的 `prompt:` 接线了——文件存在就用文件。
    文件不存在时仍回落到内置的两套（政策版 / 通用版），行为与以前一致。
    这样以后改某一类的提示词只改 prompts/*.md，不用动代码。
    """
    if profile:
        try:
            from .profiles import resolve_by_type

            meta = resolve_by_type(profile)
        except Exception:                                        # noqa: BLE001
            meta = None
        if meta is not None and meta.prompt:
            text = _profile_prompt(meta.prompt)
            if text:
                # 文件内容与内置模板一致时返回内置常量本身：调用方（和测试）按
                # 对象同一性判断「用的是哪一套」，不能因为读了一次文件就变成另一个对象。
                if text.strip() == _QA_SYSTEM.strip():
                    return _QA_SYSTEM
                if text.strip() == _QA_SYSTEM_GENERIC.strip():
                    return _QA_SYSTEM_GENERIC
                return text
    return _QA_SYSTEM if profile in ("", "policy_notice") else _QA_SYSTEM_GENERIC

# Evidence 契约的字段就是对外 JSON 的字段（见 contracts.Evidence）。
_EVIDENCE_FIELDS: tuple[str, ...] = tuple(Evidence.__dataclass_fields__)
# 多类型库的 doc_type 存的是 profile id，出处里显示成中文更可读。
_DOC_TYPE_CN = {"policy_notice": "政策", "legal_contract": "法规/合同",
                "technical_doc": "技术文档", "textbook": "教材",
                "tabular": "表格数据", "literary": "文学", "unknown": ""}
_FIELD_DEFAULTS: dict[str, Any] = {"score": 0.0, "rank": 0, "year": 0}


# ============================================================
# 小工具：Hit / dict 都能读，输出统一成 JSON 字段
# ============================================================
def _hit_field(hit: Any, name: str, default: Any = "") -> Any:
    """从 Hit（鸭子类型）或 dict 里取一个字段；None 也按缺省处理。"""
    if isinstance(hit, dict):
        value = hit.get(name, default)
    else:
        value = getattr(hit, name, default)
    return default if value is None else value


def _citation(hit: Any) -> str:
    """只渲染库里真的有的字段；没有年度的库不再显示「0年·，发布机构：」。"""
    labels = []
    region = _hit_field(hit, "region", "")
    year = _hit_field(hit, "year", 0)
    doc_type = _hit_field(hit, "doc_type", "")
    if region:
        labels.append(str(region))
    if year:
        labels.append(f"{year}年")
    if doc_type:
        labels.append(_DOC_TYPE_CN.get(str(doc_type), str(doc_type)))
    authority = _hit_field(hit, "authority", "")
    if authority:
        labels.append(f"发布机构：{authority}")
    return f"（{chr(183).join(labels)}）" if labels else ""


def _format_context(hits: Iterable[Any]) -> str:
    """把检索结果拼成带编号、地区、年度、文种、机构的上下文。"""
    parts = []
    for hit in hits:
        parts.append(
            f"[{_hit_field(hit, 'rank', '?')}] "
            f"出自《{_hit_field(hit, 'source', '未知')}》{_citation(hit)}"
            f"【{_hit_field(hit, 'section', '-')}】：" + chr(10) +
            f"{_hit_field(hit, 'text', '')}"
        )
    return (chr(10)+chr(10)).join(parts) or "（没有检索到可用的参考资料）"


def _build_messages(question: str, hits: Iterable[Any],
                    system: str | None = None) -> list[dict]:
    """生成接口统一吃 OpenAI 风格的 messages，与 llm.chat_once 对齐。"""
    template = system or _QA_SYSTEM
    return [
        {"role": "system", "content": template.format(context=_format_context(hits))},
        {"role": "user", "content": question},
    ]


def _evidence_dict(hit: Any) -> dict:
    """一条证据 → 可 JSON 序列化的 dict（字段与 contracts.Evidence 一致）。"""
    out: dict[str, Any] = {}
    for name in _EVIDENCE_FIELDS:
        value = _hit_field(hit, name, _FIELD_DEFAULTS.get(name, ""))
        if name == "score":
            value = float(value or 0.0)
        elif name in ("rank", "year"):
            value = int(value or 0)
        out[name] = value
    return out


def _route_for(rerank: bool) -> str:
    """实际走的检索配方。L1 = 简单事实题的单链路。"""
    return "L1:hybrid+rerank" if rerank else "L1:hybrid"


# ============================================================
# 默认实现（只在没有被注入时才调用；全部懒加载）
# ============================================================
def _default_generator(messages: list[dict]) -> str:
    from .llm import chat_once

    return chat_once(messages)


def _rerank_hits(question: str, hits: list, k: int) -> list:
    """对多库召回的候选做重排。失败就降级为原顺序，不让问答整体挂掉。"""
    if not hits:
        return []
    try:
        from .rerank import rerank as rerank_api

        ranked = rerank_api(question, [hit["text"] if isinstance(hit, dict)
                                       else getattr(hit, "text", "") for hit in hits])
        out = []
        for rank, (index, score) in enumerate(ranked[:k], 1):
            hit = hits[index]
            if isinstance(hit, dict):
                hit = dict(hit)
                hit["score"] = float(score)
                hit["score_label"] = "重排分（越大越相关）"
                hit["rank"] = rank
            else:
                hit.score = float(score)
                hit.score_label = "重排分（越大越相关）"
                hit.rank = rank
            out.append(hit)
        return out
    except Exception:                                       # noqa: BLE001
        # 重排是锦上添花；接口挂了就退回召回顺序（和 retrievers.search_rerank 一致）。
        return list(hits[:k])


def _bind_default_retriever(kb_id: str | None, rerank: bool) -> Callable[..., list]:
    """把默认检索器绑定成统一的 ``(question, k=k) -> list[Hit]``。"""

    def _retrieve(question: str, k: int = DEFAULT_K) -> list:
        if kb_id is None:
            if rerank:
                from .retrievers import search_rerank

                return search_rerank(question, k=k)
            from .retrievers import search_hybrid

            return search_hybrid(question, k=k)

        from .retrievers import search_hybrid_for

        if not rerank:
            return search_hybrid_for(kb_id, question, k=k)
        # 多库没有现成的 search_rerank_for：先多召回，再用同一套 rerank 精排。
        candidates = search_hybrid_for(kb_id, question, k=max(k * 3, 30))
        return _rerank_hits(question, list(candidates), k)

    return _retrieve


# ============================================================
# 对外：一次问答
# ============================================================
def ask(
    question: str,
    kb_id: str | None = None,
    *,
    k: int = DEFAULT_K,
    rerank: bool = True,
    retriever: Callable[..., list] | None = None,
    generator: Callable[[list[dict]], str] | None = None,
) -> dict:
    """跑完一次问答，返回手机端可直接消费的 dict。

    参数
    ----
    question : str
        用户原始问题。空字符串或纯空白会立刻抛 ValueError（不浪费检索/模型调用）。
    kb_id : str | None
        知识库 id；None 表示默认库。会原样回显在返回值里。
    k : int
        交给生成层的证据条数，默认 12。
    rerank : bool
        是否在召回后精排。默认 True；多库路径会先多召回再精排。
    retriever : callable | None
        注入检索器，签名 ``(question, k=...) -> list[Hit]``。
        只有为 None 时才用现有 `ragbot.retrievers` 的实现。
    generator : callable | None
        注入生成器，签名 ``(messages: list[dict]) -> str``（与 llm.chat_once 一致）。
        只有为 None 时才调用真实模型。

    返回
    ----
    dict，至少有：
        answer       str   —— 模型回答（生成器返回什么就是什么）
        evidence     list  —— 证据列表，每项字段同 contracts.Evidence（JSON 友好）
        kb_id        str   —— 回显的库 id；None 记为 "default"
        latency_ms   float —— 整条链路耗时（毫秒）
        route        str   —— 实际配方，如 "L1:hybrid+rerank"

    另外附带 ``question`` / ``k`` / ``retrieval_ms`` / ``generation_ms`` /
    ``evidence_count``，方便手机端做 trace 与埋点。
    """
    if not isinstance(question, str):
        raise TypeError("question 必须是 str")
    if not question.strip():
        raise ValueError("question 不能为空")
    if int(k) <= 0:
        raise ValueError("k 必须为正整数")

    started = time.perf_counter()

    retrieve_fn = retriever if retriever is not None else _bind_default_retriever(kb_id, rerank)
    t_retrieval = time.perf_counter()
    hits = list(retrieve_fn(question, k=int(k)) or [])
    retrieval_ms = (time.perf_counter() - t_retrieval) * 1000.0

    generate_fn = generator if generator is not None else _default_generator
    messages = _build_messages(question, hits)
    t_generation = time.perf_counter()
    raw = generate_fn(messages)
    generation_ms = (time.perf_counter() - t_generation) * 1000.0

    answer = raw if isinstance(raw, str) else str(raw)
    evidence = [_evidence_dict(hit) for hit in hits]

    return {
        "answer": answer,
        "evidence": evidence,
        "kb_id": kb_id or DEFAULT_KB,
        "latency_ms": (time.perf_counter() - started) * 1000.0,
        "route": _route_for(rerank),
        # ---- 便于手机端 trace 的附加字段 ----
        "question": question,
        "k": int(k),
        "evidence_count": len(evidence),
        "retrieval_ms": retrieval_ms,
        "generation_ms": generation_ms,
    }


# ============================================================
# 预热：把慢的一次性开销挪到服务启动时
# ============================================================
def _default_store_opener(kb_id: str | None):
    if kb_id is None:
        from .store import get_store

        return get_store()
    from .store import get_store_for

    return get_store_for(kb_id)


def _default_doc_loader(kb_id: str | None) -> list:
    if kb_id is None:
        from .store import get_all_docs

        return get_all_docs()
    from .store import get_all_docs_for

    return get_all_docs_for(kb_id)


def _default_bm25_builder(kb_id: str | None):
    if kb_id is None:
        from .retrievers import _build_bm25

        return _build_bm25()
    from .retrievers import _build_bm25_for

    return _build_bm25_for(kb_id)


def _default_prober(kb_id: str | None, question: str, k: int) -> list:
    if kb_id is None:
        from .retrievers import search_hybrid

        return search_hybrid(question, k=k)
    from .retrievers import search_hybrid_for

    return search_hybrid_for(kb_id, question, k=k)


def warmup(
    kb_id: str | None = None,
    *,
    store_opener: Callable[[str | None], Any] | None = None,
    doc_loader: Callable[[str | None], list] | None = None,
    bm25_builder: Callable[[str | None], Any] | None = None,
    prober: Callable[[str | None, str, int], list] | None = None,
) -> dict:
    """预热一个库：打开向量库 → 读全量片段 → 建 BM25 → 跑一次假查询。

    返回各步耗时（毫秒）::

        {
          "kb_id": "default",
          "chunks": 17737,
          "ok": True,
          "steps": {
            "open_store_ms": ...,
            "load_docs_ms": ...,
            "build_bm25_ms": ...,
            "probe_ms": ...
          },
          "total_ms": ...
        }

    现有 `store` / `retrievers` 里的加载函数都带 lru_cache，所以**重复调用
    不会报错**，第二次只是命中缓存、耗时接近 0。

    四个依赖都可在测试里注入（签名依次是 ``(kb_id)``、``(kb_id)``、
    ``(kb_id)``、``(kb_id, question, k)``），注入后本函数完全不碰网络。
    """
    steps: dict[str, float] = {}
    started = time.perf_counter()

    opener = store_opener if store_opener is not None else _default_store_opener
    loader = doc_loader if doc_loader is not None else _default_doc_loader
    builder = bm25_builder if bm25_builder is not None else _default_bm25_builder
    probe = prober if prober is not None else _default_prober

    t = time.perf_counter()
    store_opener_result = opener(kb_id)                     # noqa: F841 —— 打开即目的
    steps["open_store_ms"] = (time.perf_counter() - t) * 1000.0

    t = time.perf_counter()
    docs = list(loader(kb_id) or [])
    steps["load_docs_ms"] = (time.perf_counter() - t) * 1000.0

    t = time.perf_counter()
    bm25 = builder(kb_id)                                   # noqa: F841 —— 建索引即目的
    steps["build_bm25_ms"] = (time.perf_counter() - t) * 1000.0

    t = time.perf_counter()
    probe(kb_id, WARMUP_QUERY, 1)
    steps["probe_ms"] = (time.perf_counter() - t) * 1000.0

    return {
        "kb_id": kb_id or DEFAULT_KB,
        "chunks": len(docs),
        "ok": True,
        "steps": steps,
        "total_ms": (time.perf_counter() - started) * 1000.0,
    }
