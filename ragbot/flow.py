# -*- coding: utf-8 -*-
"""端到端接线：意图 → 编排 → 角色 → 答案（把零件组装成一条真链路）。

之前各模块是分开验的：intent 单独测、orchestrator 单独测、agents 单独测、
pipeline 单独测。这个模块负责**把它们串起来**，回答"多智能体到底跑没跑起来"。

设计：
    answer(question)
      ├─ intent.parse_rules     自然语言 → IntentSlots
      ├─ Orchestrator.choose    选档 L0/L1/L2/L3
      ├─ Orchestrator.run       按档位调用注入的 handler
      └─ 默认 handler           检索（retrievers）/ 生成（llm）/ 审校（确定性）

约束：
1. 模块顶层零重型 import：retrievers / llm 都在函数体内懒加载。
2. 所有 handler 可注入；测试与离线场景不调网络。
3. 槽位不足（needs_clarify）时只追问，不检索、不生成。
"""
from __future__ import annotations

import contextvars
import os
import re
import time
import uuid
from dataclasses import asdict
from pathlib import Path
from typing import Any, Callable, Mapping

from .contracts import Cell, Evidence, IntentSlots, Verdict
from .orchestrator import Orchestrator

# 提示词/重排复用 pipeline 里已经验证过的那一套，避免"两套实现、两套质量"。
# 延迟 import 会污染模块级依赖，所以在函数里取。


# ---------------------------------------------------------------------------
# 默认 handlers（懒加载真实模块；可被调用方整体替换）
# ---------------------------------------------------------------------------
def _supports_meta_filters(kb_id: str | None) -> bool:
    """只有政策库的切片带 region/year 元数据；别的库拿地区去过滤会**一条都检不到**。

    实测：「北京市养老服务合同…保证金上限」被判成 region=北京 → 法规库 0 条 → 空上下文 → 拒答，
    而同一问题不过滤就能答对。过滤可以有，但不能把没有该字段的库过滤成空的。
    """
    if not kb_id:
        return True                      # 默认库就是政策库
    from .kb import find_kb

    meta = find_kb(kb_id)
    return meta is None or meta.profile == "policy_notice"


def _evidence_k(default: int = 12) -> int:
    """送进写作官的证据条数。RAGBOT_EVIDENCE_K 可调：调小更快，但要重新评测才知道掉多少。"""
    try:
        value = int(os.environ.get("RAGBOT_EVIDENCE_K", "") or default)
    except ValueError:
        return default
    return max(4, min(24, value))


def _kb_list(kb_id: str | None = None, kb_ids: list[str] | None = None) -> list[str]:
    """单库 / 多库参数归一：返回 kb id 列表，空串表示默认库。

    调用方仍可以只传 `kb_id`（老接口）；传了 `kb_ids` 就以它为准，去重保序。
    """
    if kb_ids:
        out = [str(item).strip() for item in kb_ids if str(item).strip()]
        out = list(dict.fromkeys(out))
        if out:
            return out
    return [kb_id or ""]


def _kb_key(kbs: list[str]) -> str:
    """缓存与日志里的「库身份」。

    单库保持原样，多库按 id 排序拼接——顺序不该影响答案，也不该产生两份缓存。
    """
    items = [kb for kb in kbs if kb]
    if not items:
        return ""
    return items[0] if len(items) == 1 else "+".join(sorted(items))


def _fuse_kb_hits(question: str, groups: list[tuple[str, list]], k: int) -> list[Evidence]:
    """多库结果：每库已排好序 → RRF 融合 → 统一重排 → 取 top-k（T4）。

    为什么只按名次融合：不同库的分数（向量距离 / BM25 / 重排分）量纲不同，
    直接比大小等于拿厘米加公斤；RRF 只看名次，这也是混合检索一直用的理由。
    """
    from .pipeline import _rerank_hits
    from .retrievers import _rrf_fuse

    key = lambda kb, item: f"{kb}\x1f{getattr(item, 'id', '') or getattr(item, 'text', '')}"  # noqa: E731
    lists = [[key(kb, item) for item in items] for kb, items in groups]
    by_key = {key(kb, item): (kb, item) for kb, items in groups for item in items}
    fused = _rrf_fuse(lists)[: max(k * 2, k)]
    picked = [by_key[item] for item, _ in fused if item in by_key]
    kb_by_id = {id(item): kb for kb, item in picked}
    merged = _rerank_hits(question, [item for _, item in picked], k=k)
    for item in merged:
        try:
            item.kb_id = kb_by_id.get(id(item), "")
        except AttributeError:                                   # 鸭子类型对象可能只读
            pass
    return merged


def _retrieve_evidence(question: str, slots: IntentSlots, kb_id: str | None = None,
                       kb_ids: list[str] | None = None) -> list[Evidence]:
    """检索官的真实实现。

    - 单库：多主体时**并发**检索，再统一重排（与之前逐字一致）；
    - 多库（T4）：每个库各检索一批 → RRF 融合 → 统一重排 → 取 top-k。
    """
    kbs = _kb_list(kb_id, kb_ids)
    if len(kbs) == 1:
        return _retrieve_single(question, slots, kbs[0] or None)
    groups = [
        (kb, _retrieve_single(question, slots, kb or None,
                              limit=max(18, _evidence_k())))
        for kb in kbs
    ]
    return _fuse_kb_hits(question, groups, k=_evidence_k())


def _retrieve_single(question: str, slots: IntentSlots, kb_id: str | None,
                     limit: int | None = None) -> list[Evidence]:
    """单库检索：多主体时**并发**检索，再统一重排。"""
    from concurrent.futures import ThreadPoolExecutor

    from . import retrievers
    from .pipeline import _rerank_hits

    k = limit or _evidence_k()
    filters = _supports_meta_filters(kb_id)
    targets = [t for t in slots.targets if t.region]
    if len(targets) >= 2:
        # 每个主体保底进上下文，避免被另一边挤掉；多库时按调用方要的条数放大配额。
        quota = max(6, (k if limit else 12) // len(targets))

        def fetch(target):
            region = target.region if filters else None
            year = target.year if filters else None
            if kb_id:
                raw = retrievers.search_hybrid_for(kb_id, question, k=18,
                                                   region=region, year=year)
            else:
                raw = retrievers.search_hybrid(question, k=18, region=region, year=year)
            return _rerank_hits(question, raw, k=quota)   # 按主体单独重排

        # 用户自己的 API Key 存在 ContextVar 里；线程池不会自动继承，逐个复制上下文。
        import contextvars

        contexts = [contextvars.copy_context() for _ in targets]
        with ThreadPoolExecutor(max_workers=min(len(targets), 6)) as pool:
            groups = list(pool.map(lambda pair: pair[0].run(fetch, pair[1]), zip(contexts, targets)))
        # 已按主体配好额，不再对合并池二次重排（否则一边会把另一边挤掉）。
        return [Evidence.from_hit(hit) for group in groups for hit in group]
    elif targets:
        # 单地区题：**地区和年份都要过滤**。只过滤地区会召回同一地区的其他年度，
        # 答案要么被别的年份带偏，要么因为信息冲突而拒答。
        target = targets[0]
        region = target.region if filters else None
        year = target.year if filters else None
        if kb_id:
            hits = retrievers.search_hybrid_for(kb_id, question, k=36, region=region, year=year)
        else:
            hits = retrievers.search_hybrid(question, k=36, region=region, year=year)
    elif kb_id:
        hits = retrievers.search_hybrid_for(kb_id, question, k=36)
    else:
        hits = retrievers.search_hybrid(question, k=36)

    hits = _rerank_hits(question, hits, k=k)
    return [Evidence.from_hit(hit) for hit in hits]


def _entity_table(got: dict) -> dict | None:
    """实体对比出表：两个对象、同一维度、各自取值与出处。

    这条链路的答案本来就是确定性模板拼的，表格只是把同样的值换个形状呈现，
    **不会出现「表里的数和正文不一样」**。
    """
    side_a, side_b = got.get("a") or {}, got.get("b") or {}
    if not side_a or not side_b:
        return None
    rows = []
    for entity, side in ((got.get("entity_a"), side_a), (got.get("entity_b"), side_b)):
        rows.append({
            "对象": entity or "",
            "维度": got.get("dimension") or "",
            "取值": str(side.get("value") or "") or "资料未提及",
            "出处": side.get("source") or "未定位",
        })
    return {"agg": "实体对比", "value": rows}


def _compare_table(cells, evidence, targets=None) -> dict | None:
    """把逐格结果渲染成表格（D3）。**两个主体以上才出表**，一个主体还是一段话。

    为什么放在最后而不是让模型写：表和句子的口径必须一致——
    表里的每一格和正文里的每一句都来自同一批 Cell，模型只负责把格子讲成话。

    三种空缺要分开说（用户分不清「库里没有」和「没检索到」）：
    * 有格子、有值 → 原值；
    * 有格子、没抽到值 → **资料未提及**（这段资料没写这件事）；
    * 连格子都没有 → **未检索到该地区**（这个地区压根没召回）。
    """
    sources = {getattr(item, "id", ""): getattr(item, "source", "") for item in (evidence or [])}
    by_region = {}
    for cell in cells or []:
        by_region[getattr(cell, "region", "") or "未标明"] = cell

    regions = []
    for target in targets or []:
        name = getattr(target, "region", "") or ""
        if name and name not in regions:
            regions.append(name)
    for name in by_region:
        if name not in regions:
            regions.append(name)

    rows = []
    for region in regions:
        cell = by_region.get(region)
        if cell is None:
            rows.append({"地区": region, "取值": "未检索到该地区", "出处": "—"})
            continue
        value = (getattr(cell, "value", "") or "").strip()
        source = ""
        for sid in getattr(cell, "source_ids", ()) or ():
            source = sources.get(sid, "") or ""
            if source:
                break
        rows.append({
            "地区": region,
            "取值": value or "资料未提及",
            "出处": source or "未定位",
        })
    if len(rows) < 2:
        return None
    return {"agg": "多地区对比", "value": rows}


def _extract_cells(question: str, slots: IntentSlots, context: dict) -> list[Cell]:
    """抽取官：按地区把证据分组，**并发**抽成结构化单元格。"""
    from concurrent.futures import ThreadPoolExecutor

    from .compare import extract_cell

    evidence = context.get("evidence") or []
    by_region: dict[str, list] = {}
    for item in evidence:
        by_region.setdefault(getattr(item, "region", "") or "", []).append(item)
    if not by_region:
        return []

    def extract_one(region: str) -> Cell:
        draft = extract_cell(question, region, by_region[region])
        return Cell(region=region, field=slots.field or "",
                    value=draft.value, unit=draft.unit, numeric_value=draft.numeric_value,
                    source_ids=tuple(draft.source_ids),
                    status="supported" if draft.value else "absent")

    with ThreadPoolExecutor(max_workers=min(len(by_region), 6)) as pool:
        return list(pool.map(extract_one, by_region))


def _version_messages(question: str, evidence: list, feedback: list | None = None) -> list[dict]:
    """版本对比题专用：把证据按年度分组，要求每个年度各答一行。"""
    by_year: dict[int, list] = {}
    for item in evidence:
        by_year.setdefault(getattr(item, "year", 0) or 0, []).append(item)
    blocks = []
    for year in sorted(by_year):
        lines = "\n".join(f"- {getattr(e, 'text', '')}" for e in by_year[year])
        blocks.append(f"【{year}版资料】\n{lines}")
    system = (
        "你是资料检索助手。下面已按年度分好资料。\n"
        "问题要求分别回答每个年度：答案必须**每个年度各一行**，格式为「YYYY版：值」，缺一不可。\n"
        "某个年度的资料里找不到时，写「YYYY版：资料未提及」，不要用另一个年度顶替。\n\n"
        + "\n\n".join(blocks)
    )
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": question}]
    if feedback:
        messages.append({"role": "user", "content":
                         "上一版未通过审校：" + "；".join(feedback) + "。请按上面的年度格式重答。"})
    return messages


_MAX_TOOL_CALLS = 1


def _tool_request_enabled() -> bool:
    """M2 开关：2026-11-25 起默认开（拒答时多问一次"该查什么"）。

    依据：7 条真实拒答里 1 条被救回来（江西面试形式，答对且带出处），代价是
    每次拒答多一次调用。关掉：RAGBOT_TOOL_REQUEST=0。
    复盘口径：接下来 20 次触发里若正确救回 < 2 条，删掉这条路径。
    """
    return os.environ.get("RAGBOT_TOOL_REQUEST", "1") != "0"


def _planner_mode() -> str:
    """A1 开关：``RAGBOT_PLANNER=rule|llm``，默认 rule。

    * ``rule``：现有规则链路，**不产出也不附加 Plan**，结果与旧版逐字一致；
    * ``llm``：额外让模型提议一个 Plan，经 ``Orchestrator.validate`` 门禁后
      只记录、不执行（A1「只提议，不放开」）。

    未知取值按 ``rule`` 处理；关掉（unset / rule）即回到旧行为，可回滚。
    """
    return (os.environ.get("RAGBOT_PLANNER", "rule") or "rule").strip().lower()


def _attach_planner_plan(result: dict, question: str, slots: IntentSlots,
                         orch: Orchestrator) -> None:
    """llm 模式下把「提议 + 门禁结果」附加到 result；不改变执行路径。"""
    from .planner import LLMPlanner

    planner = LLMPlanner()
    try:
        plan = planner.propose(question, slots)
    except Exception as exc:                                     # noqa: BLE001
        # 提议失败不能拖垮答题：记录原因，主链路照常返回。
        result["planner"] = {
            "mode": "llm",
            "plan": None,
            "executed": False,
            "problems": [f"planner 调用失败：{type(exc).__name__}: {exc}"],
        }
        return
    problems = list(planner.last_problems)
    if plan is not None:
        problems.extend(orch.validate(plan))
    result["planner"] = {
        "mode": "llm",
        "plan": asdict(plan) if plan is not None else None,
        "executed": False,          # A1：计划再合法也不执行
        "problems": problems,
    }


def _strip_tool_block(text: str) -> str:
    """最终答案里不能残留协议块——用户不该看到 JSON。"""
    cleaned = re.sub(r"```json\s*\{.*?\}\s*```", "", text or "", flags=re.S)
    return cleaned.strip() or (text or "").strip()


# 提示词里的出处**格式说明**被模型抄进拒答的情况（2026-11-29 真跑任务时见到）：
# 「我无法回答。【出处：《文件名》· 发布机构 · 年度】」。这是模板占位符，不是真引用。
_CITATION_TEMPLATES = (
    "【出处：《文件名》· 发布机构 · 年度】",
    "【出处：《文件名》· 年度】",
)


def _strip_citation_template(text: str) -> str:
    """只删提示词模板占位符；真实出处（有具体文件名）一个字节都不动。"""
    out = text or ""
    for template in _CITATION_TEMPLATES:
        out = out.replace(template, "")
    return out.rstrip()


# 模型有时会把【参考资料】的抬头原样抄进正文：
# 「7出自《xxx.pdf》（academic_paper）【Methods > Data sources】」。这是内部编号，
# 不该出现在回答里（2026-12-08 实测）。
_EVIDENCE_ECHO = re.compile(
    r'^\s*\d+\s*出自《[^》]+》(?:\s*（[^）]*）)?(?:\s*【[^】]*】)?\s*$', re.M)


def _strip_evidence_echo(text: str) -> str:
    return _EVIDENCE_ECHO.sub("", text or "").strip()


def _system_template(kb_id: str | None) -> str | None:
    """按库的 profile 选提示词；找不到库就沿用默认（政策版）。"""
    if not kb_id:
        return None
    from .kb import find_kb
    from .pipeline import system_template_for

    meta = find_kb(kb_id)
    return system_template_for(meta.profile if meta else "")


# 用「无法回答」开头，是为了让下游三个判断（_is_refusal / refusal_state / _verify）
# 用同一套标记就能认出这是拒答，而不是「写了答案但没引用」。
_OUT_OF_SCOPE_ANSWER = (
    "根据现有资料，我无法回答这个问题：这个知识库里没有和它相关的内容。"
    "可以换个问法，或者在「资料」里补上相关文件再问我。"
)


def _scope_limit() -> float:
    """串库保护的重排阈值；设成 0 或负数就关闭。默认 0.01。"""
    raw = os.environ.get("RAGBOT_SCOPE_RERANK", "0.01")
    try:
        return float(raw)
    except (TypeError, ValueError):
        return 0.01


def _out_of_scope(evidence) -> bool:
    """证据和问题明显无关时直接拒答（2026-12-06）。

    为什么要有：拿政策库问「简爱为什么离开桑菲尔德」，检索照样会返回片段，
    模型会先写一版、审校判「有证据却拒答」、再写一版——**两次生成，50 秒**，
    最后给出的还是一句拒答。

    判据只用重排分：rerank-pro 对完全无关的片段打出来的几乎是 0
    （实测 0.0000–0.0031），对真正能答的题最低也有 0.53。
    阈值 0.01 离两边都很远，**宁可让模型答一句「没有」，也不错杀一道能答的题**。
    重排没跑（接口挂了、退回 RRF 顺序）时不判断——那时的 score 不是 0..1 的重排分。
    """
    limit = _scope_limit()
    if limit <= 0:
        return False
    scores = []
    for item in evidence or []:
        if "重排" not in (getattr(item, "score_label", "") or ""):
            continue
        try:
            scores.append(float(getattr(item, "score", 0.0)))
        except (TypeError, ValueError):
            continue
    if not scores:
        return False
    return max(scores) < limit


def _generate(question: str, slots: IntentSlots, context: dict, kb_id: str | None = None,
              style: str = ""):
    from .llm import chat_once
    from .pipeline import _build_messages, style_directive

    evidence = context.get("evidence") or []
    if _out_of_scope(evidence):
        return _OUT_OF_SCOPE_ANSWER

    # 对比题两边都没抽到值：表里已经写明「资料未提及」，正文不能再让模型用常识补成
    # 「完全相同/完全不同」——这正是 12-07 实测里前后矛盾的来源。
    cells0 = context.get("cells") or []
    if (getattr(slots, "intent", "") == "compare" and cells0
            and not any((getattr(cell, "value", "") or "").strip() for cell in cells0)):
        names = [getattr(t, "region", "") for t in (getattr(slots, "targets", None) or [])]
        names = [name for name in names if name] or [getattr(c, "region", "") for c in cells0]
        who = "、".join(dict.fromkeys(name for name in names if name)) or "这些地区"
        return f"资料未提及{who}的相关内容，无法比较它们是否相同。"

    verdict = context.get("verdict")
    reasons = (verdict.get("reasons", []) if isinstance(verdict, dict)
               else getattr(verdict, "reasons", [])) or []

    if getattr(slots, "intent", "") == "version_diff":
        return _version_answer(question, evidence, reasons)

    system = _system_template(kb_id)
    suffix = style_directive(style)
    if suffix:
        # 风格只追加在系统提示词尾部，不碰证据与硬性要求；未知档位什么都不加。
        from .pipeline import _QA_SYSTEM

        system = (system or _QA_SYSTEM) + "\n\n" + suffix
    if context.get('_web_numbered_citations'):
        from .pipeline import _QA_SYSTEM
        system = (system or _QA_SYSTEM) + (
            '\n\n本次界面只接受正文：不要 JSON，不要代码围栏。写作要求：'
            '\n1. 第一行先写一句结论（1–2 句，不要以「#」或「-」开头），不要复述问题；'
            '\n2. 答案覆盖两个以上话题时分成小节：每节另起一行写「## 1. 小节名」，下面用「- 」逐条列要点（例如「## 1. 报考条件」下列 3–5 条）；只有一个话题时直接给结论，不分节；'
            '\n3. 每条用「- **关键词**：说明」的写法，关键词不超过 12 字；'
            '\n4. 每个要点末尾用【n】标一次出处，n 是参考资料编号；一条要点最多标两个编号，不要连续堆三个以上；同一段里同一个编号只标一次；不要在末尾写【出处：《文件名》…】这种整段出处；'
            '\n5. 只写资料里有依据的内容；资料没写就直说「资料未提及」，不要用常识补；'
            '\n6. 不要写「根据以上资料」「综上所述」这类套话；'
            '\n7. 多条资料说法不一致时，分别写出并标注出处，不要自行合并成一个结论。'
            '\n8. 不要复述参考资料的编号、文件名、章节标题或资料类型；正文只用【n】标出处。'
            '\n9. 公式用 LaTeX 写在 $...$（行内）或 $$...$$（独立成行）里；分式用 \\frac{{分子}}{{分母}}，不要只写「A 除以 B」。'
        )
    messages = _build_messages(question, evidence, system)
    if context.get('_web_numbered_citations'):
        messages.append({'role':'user','content':'请直接输出正文（不要 JSON、不要代码围栏）。第一行先写一句结论，再按上面的结构分点作答。'})
    cells = context.get("cells") or []
    if cells:
        rows = [f"{getattr(cell, 'region', '')}："
                f"{getattr(cell, 'value', None) or '资料未提及'}" for cell in cells]
        messages.append({"role": "user",
                         "content": "已抽取的结构化结果：\n" + "\n".join(rows)})
        if len(cells) > 1:
            messages.append({"role": "user",
                             "content": "请分别写出各地区的结果，并明确判断它们是否相同。"})
    verdict = context.get("verdict")
    reasons = (verdict.get("reasons", []) if isinstance(verdict, dict)
               else getattr(verdict, "reasons", [])) or []
    if reasons:
        messages.append({"role": "user", "content":
                         "上一版未通过审校：" + "；".join(reasons) + "。请据此修正后重答。"})
    return _strip_evidence_echo(_strip_citation_template(_complete(messages)))


def _complete(messages: list, *, json_mode: bool = False) -> str:
    """生成一次答复：界面挂着流式出口就边说边给，否则一次性拿完整结果。

    两个约束：
    1. **流式只影响「先看到什么」**：返回值始终是完整文本，审校、回退、
       缓存全都按完整文本走，口径不变。
    2. **流式失败就退回一次性调用**：网络抖动不能让一次问答挂掉。
    """
    from .llm import chat_once, chat_stream, token_sink

    sink = token_sink()
    if sink is None:
        return chat_once(messages)

    from .stream_text import AnswerStream

    forward = sink
    if json_mode:
        # 界面要的是 JSON（answer + suggestions）；只把 answer 的值流出去，
        # 不然用户会先看到一串 {"answer": "..."
        extractor = AnswerStream()

        def forward(piece: str) -> None:
            delta = extractor.feed(piece)
            if delta:
                sink(delta)

    from .llm import GenerationCancelled

    pieces = []
    try:
        for piece in chat_stream(messages):
            pieces.append(piece)
            forward(piece)
    except GenerationCancelled:
        # 用户点了停止：不要退回一次性调用，那等于把用户取消的动作变成"再跑一遍"
        raise
    except Exception:                                   # noqa: BLE001
        return chat_once(messages)
    return "".join(pieces)


def _version_answer(question: str, evidence: list, reasons: list) -> str:
    """版本对比题：生成 → 按年度自检 → 有缺口带证据重答一次。

    为什么要有这一步（2026-11-23）：江苏那道版本题，检索和提示词都对，
    模型却把 2025 版的值写成了 2026 版的（串年）。检测手段仓库里本来就有
    （`ragbot/version_qa.py`），只是此前只接在旧的单库入口 `app.py`，多智能体
    链路没有 import。这里把它接回来，逻辑与 app.py 一致：

    * 没有缺口 → 直接用第一版，不额外调模型；
    * 有缺口 → 带着缺口说明重答一次；
    * 重答把第一版里有出处的值删掉了（lost_grounded）→ 保留第一版，宁可不改也不改坏。
    """
    from .llm import chat_once
    from .version_qa import correction_message, lost_grounded, version_gaps, version_years

    first = chat_once(_version_messages(question, evidence, reasons))
    years = version_years(question)
    if not years:
        return first
    gaps = version_gaps(first, evidence, years)
    if not gaps:
        return first
    second = chat_once(_version_messages(question, evidence, reasons) + [
        {"role": "assistant", "content": first},
        {"role": "user", "content": correction_message(gaps, question, evidence)},
    ])
    return first if lost_grounded(first, second, evidence) else second


def _relaxed_slots(slots: IntentSlots) -> IntentSlots:
    """去掉地区/年度约束，用于"检索为空"时的重检。

    这是本项目踩过的坑：意图层从"北京市养老服务合同…"里抽出 region=北京，
    而该库没有 region 元数据 → 过滤成 0 条。重检时先放下过滤，宁可多召回。
    """
    if not getattr(slots, "targets", None):
        return slots
    from dataclasses import replace

    return replace(slots, targets=[])


def _merge_evidence(*groups, limit: int | None = None) -> list:
    """按 id 去重合并证据，只增不减；总条数封顶，避免重检把上下文撑爆。"""
    merged, seen = [], set()
    for group in groups:
        for item in group or []:
            key = getattr(item, "id", "") or getattr(item, "text", "")
            if key in seen:
                continue
            seen.add(key)
            merged.append(item)
    return merged[: limit or _evidence_k() * 2]


# 空证据兜底（2026-11-30 质量收尾）：检索与回退都拿不到证据时，产品只给固定拒答，
# 不把模型的自由发挥当答案。回退重检仍在前面跑，这里只兜最终结果。
_FIXED_REFUSAL = (
    "根据现有资料，我无法回答这个问题。"
    "检索没有找到可以引用的原文——可能是资料里没写，也可能是范围（地区、年度）选窄了。"
)
_REFUSAL_MARKS = ("无法回答", "资料中没有", "资料未提及", "未提及", "没有找到")


def _is_refusal_text(text: str) -> bool:
    return any(mark in (text or "") for mark in _REFUSAL_MARKS)


def _empty_evidence_refusal(result: dict, *, has_table: bool = False) -> bool:
    """证据、格子、表格都没有时，把模型自由发挥换成固定拒答。返回是否替换。"""
    if result.get("tier") == "L0" or has_table or result.get("cells") or result.get("evidence"):
        return False
    text = (result.get("answer") or "").strip()
    if not text or _is_refusal_text(text):
        return False
    result["answer"] = _FIXED_REFUSAL
    result["refused_by_guard"] = True
    result["verdict"] = {"ok": False, "layer": "citation",
                         "reasons": ["证据为空：固定拒答"]}
    result.setdefault("trace", []).append({
        "step": "empty_context_guard", "agent": "编排", "ms": 0.0, "ok": True,
        "reason": "证据为空：固定拒答，不采用模型自由发挥",
    })
    return True


def _verify(question: str, slots: IntentSlots, context: dict) -> Verdict:
    """审校官：只判"能不能放行"，并把失败定位到层（layer 决定回退去哪）。

    刻意保守：
    - 假拒答只在**有证据**且**不是"是否规定"题**时判定——那类题拒答往往是对的。
    - 零证据且不拒答 = 很可能在编，判失败（回退会去检索，而不是逼模型硬答）。
    """
    answer_text = (context.get("answer") or "").strip()
    evidence = context.get("evidence") or []
    refused = any(mark in answer_text for mark in ("无法回答", "资料中没有", "资料未提及", "未提及"))
    has_citation = ("出处" in answer_text) or bool(re.search(r"【\d+】", answer_text))
    if not answer_text:
        return Verdict(ok=False, layer="citation", reasons=["答案为空"])
    # 对比题每格都抽不到值时的固定回答就是「资料未提及」，不是假拒答；
    # 不放过它，审校会一直判失败，白白多跑两轮重写（12-07 实测 47 秒的由来）。
    cells = context.get("cells") or []
    all_cells_missing = bool(cells) and not any(
        (getattr(cell, "value", "") or "").strip() for cell in cells)
    if (refused and evidence and not all_cells_missing
            and getattr(slots, "intent", "") != "absent_check"):
        return Verdict(ok=False, layer="refusal", reasons=["有证据却拒答"])
    if not evidence and not refused:
        return Verdict(ok=False, layer="citation", reasons=["没有检索到任何证据"])
    # 版本题的输出格式是「YYYY版：值」，按设计不含出处；对它要求出处只会白跑两轮。
    if (evidence and not refused and not has_citation
            and getattr(slots, "intent", "") != "version_diff"):
        return Verdict(ok=False, layer="citation", reasons=["答案未标出处"])
    return Verdict(ok=True, layer="", reasons=[])


def build_default_handlers(kb_id: str | None = None, kb_ids: list[str] | None = None,
                           style: str = "") -> dict[str, Callable[..., Any]]:
    """四个官的**真实实现**（绑定方法），直接满足编排器的 handler 协议。"""
    from .agents import ExtractorAgent, RetrieverAgent, VerifierAgent, WriterAgent

    retriever = RetrieverAgent(lambda q, s, c: _retrieve_evidence(q, s, kb_id, kb_ids))
    extractor = ExtractorAgent(_extract_cells)
    writer = WriterAgent(lambda q, s, c: _generate(q, s, c, kb_id, style=style))
    verifier = VerifierAgent(_verify)
    return {
        "retrieve": retriever.run,
        "extract": extractor.run,
        "generate": writer.run,
        "verify": verifier.run,
    }


# ---------------------------------------------------------------------------
# 主入口
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 答案缓存（C0 内存 + C1 SQLite，精确匹配）
#   - 只在「答对了」时写入；语料 sha 变了自动失效
#   - 提示词/链路一改就要改 _CACHE_VERSION，老缓存自然作废
#   - 语义缓存（C2）没接：它需要先算一次 query 向量，省不下多少，还会引入误命中
#   - 命名：C = Cache 层，L = Layer 调度档位，两套不要混（2026-11-17 统一）
# ---------------------------------------------------------------------------
_CACHE = None
_CACHE_VERSION = "flow-9"   # 12-08：正文改「小节 + 要点」结构，引用最多两个、其余收进「…」


def _cache():
    if os.environ.get("RAGBOT_CACHE") == "0":
        return None
    global _CACHE
    if _CACHE is None:
        from . import config
        from .cache import Cache

        target = os.environ.get("RAGBOT_CACHE_PATH") or (Path(config.DATA_DIR) / "cache" / "answers.sqlite")
        _CACHE = Cache(path=Path(target))
    return _CACHE


def _kb_sha(kb_id: str | None) -> str:
    """库身份：优先用语料 sha；老库没有 sha 就用「块数/维度/建库日期」拼一个。

    没有这一层，简爱库和政策库会**静默不缓存**——它们建库更早，meta 里没有 corpus_sha256。
    多库（T4）用「+」拼起来的库身份，逐库取 sha 再拼；任何一个库认不出来就不缓存。
    """
    if not kb_id:
        return ""
    from .kb import find_kb

    parts = []
    for single in str(kb_id).split("+"):
        meta = find_kb(single)
        if meta is None:
            return ""
        if meta.corpus_sha256:
            parts.append(meta.corpus_sha256)
        else:
            parts.append(f"{meta.kb_id}|{meta.chunk_count}|{meta.dim}|{meta.embed_model}")
    return "|".join(parts)


_CURRENT_USER: contextvars.ContextVar[str] = contextvars.ContextVar("ragbot_user", default="")


def _current_user() -> str:
    """当前用户：显式传参 > 环境变量 RAGBOT_USER > 空（单机默认）。"""
    return os.environ.get("RAGBOT_USER") or _CURRENT_USER.get() or ""


def _cache_scope(kb_id: str | None, user_id: str = "", style: str = "") -> dict:
    # user 进 scope：同机多用户时缓存不能串号（2026-11-23）
    # style 只在非默认档时进 scope：默认档沿用老键，老缓存不作废
    scope = {"kb": kb_id or "default", "v": _CACHE_VERSION,
             "user": user_id or _current_user()}
    if style:
        scope["style"] = style
    return scope


def _cache_get(question: str, kb_id: str | None, user_id: str = "", style: str = ""):
    store = _cache()
    sha = _kb_sha(kb_id)
    if store is None or not sha:
        return None
    key = re.sub(r"\s+", "", question)
    scope = _cache_scope(kb_id, user_id, style)
    hit = store.get_l0(kb_id or "default", key, scope, sha, saved_calls=1, saved_seconds=10.)
    if hit is None:
        hit = store.get_l1(kb_id or "default", key, scope, sha, saved_calls=1, saved_seconds=10.)
    return hit


def _cache_put(question: str, kb_id: str | None, result: dict, user_id: str = "",
               style: str = "") -> None:
    store = _cache()
    sha = _kb_sha(kb_id)
    if store is None or not sha:
        return
    # table 也要进缓存：对比题的表格是算出来的，命中缓存时不能只剩一段文字
    payload = {k: result.get(k) for k in ("tier", "reason", "answer", "evidence",
                                          "verdict", "kb_id", "slots", "table")}
    key = re.sub(r"\s+", "", question)
    scope = _cache_scope(kb_id, user_id, style)
    store.put_l0(kb_id or "default", key, scope, sha, payload)
    store.put_l1(kb_id or "default", key, scope, sha, payload)


def _replay(hit: dict, question: str, slots, kb_id: str | None, turn_id: str,
            started: float, slot_sources: dict, route) -> dict:
    """缓存命中：还原成和正常返回同结构的 dict。"""
    result = dict(hit)
    result.update({"question": question, "turn_id": turn_id, "cache_hit": True,
                   "tier": hit.get("tier") or getattr(route, "tier", ""),
                   "steps": [], "trace": []})
    verdict = result.get("verdict") or {}
    judged = "pass" if (verdict.get("ok", True) if isinstance(verdict, dict) else True) else "fail"
    _log_turn(question, slots, slot_sources, route, judged,
              (time.perf_counter() - started) * 1000, kb_id, result, turn_id, cache_hit=True)
    return result


_TRACE_LOGS: dict[str, Any] = {}


def _trace_sink():
    """按天分的日志文件；RAGBOT_TRACE=0 关闭，RAGBOT_LOG_DIR 可改目录（测试用）。"""
    if os.environ.get("RAGBOT_TRACE") == "0":
        return None
    from . import config
    from .trace_log import daily_log

    log_dir = Path(os.environ.get("RAGBOT_LOG_DIR") or config.LOG_DIR)
    log = _TRACE_LOGS.get(str(log_dir))
    if log is None:
        log = _TRACE_LOGS[str(log_dir)] = daily_log(log_dir)
    return log


def _refusal_state_for(result: dict) -> dict | None:
    """D7 拒答三态：只写进记录，供复盘；不参与拒答决策。"""
    if result.get("table") or result.get("tables"):
        return None
    answer = (result.get("answer") or "").strip()
    if not answer:
        return None
    try:
        from .refusal_state import classify

        parts = []
        for item in result.get("evidence") or []:
            parts.append(str(item.get("text") or "") if isinstance(item, dict)
                         else str(getattr(item, "text", "") or ""))
        return classify(answer, "\n".join(parts))
    except Exception:                                            # noqa: BLE001
        return None


def _log_turn(question, slots, slot_sources, route, judged, latency_ms, kb_id, result, turn_id="", cache_hit=False, user_id=""):
    """写一条问答日志。日志坏掉不能影响回答，所以整段吞异常。"""
    try:
        sink = _trace_sink()
        if sink is None:
            return
        evidence = result.get("evidence") or []
        sink.append(
            query=question, slots=slots, slot_sources=slot_sources,
            route=getattr(route, "tier", "") if not isinstance(route, str) else route,
            judged=judged, latency_ms=latency_ms,
            extra={
                "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "kb_id": kb_id or "default",
                "tier": getattr(route, "tier", "") if not isinstance(route, str) else route,
                "answer": (result.get("answer") or "")[:4000],
                "evidence_ids": [e.get("id", "") for e in evidence[:20] if isinstance(e, dict)],
                "evidence_n": len(evidence),
                "session_id": os.environ.get("RAGBOT_SESSION", ""),
                "user_id": user_id or _current_user(),
                "turn_id": turn_id,
                "cache_hit": bool(cache_hit),
                "feedback": "",
                "filters_relaxed": bool(result.get("filters_relaxed")),
                "confidence": (result.get("confidence") or {}).get("level", ""),
                # D7：拒答三态只做复盘标注（2026-11-30 接上日志，不改行为）
                "refusal_state": _refusal_state_for(result),
                # A4：轨迹页要靠这两项还原「哪一步失败、回退到哪」。
                # 只加字段，不改已有字段的含义；旧日志没有这两项时接口会退化为推断。
                "steps": [step for step in (result.get("trace") or [])
                          if isinstance(step, dict)][:40],
                "verdict": result.get("verdict"),
            },
        )
    except Exception:                                            # noqa: BLE001
        pass


def _compare_pair(entities, slots) -> list[str]:
    """两主体对比的实体对。

    调用方显式给了就用；否则取槽位里的地区——但**必须两个不同的地区**：
    「云南公告…2025年2月2日…」会被解析成 [云南2026, 云南2025]，
    同一个地方和自己比，只会得到一句没意义的"两者相同"。
    """
    pair = [str(e) for e in (entities or []) if e]
    if len(pair) == 2:
        return pair
    regions = list(dict.fromkeys(
        getattr(target, "region", "")
        for target in (getattr(slots, "targets", None) or [])
        if getattr(target, "region", "")))
    return regions if len(regions) == 2 else []


def _effective_question(question: str, decision) -> str:
    """会话消解后用来检索/生成的问题。

    为什么需要：用户说"那上海呢"，槽位里已经有地区/年度/事项，但**这句话本身**
    不含任何信息，直接拿去检索只会召回到该地区最泛的段落。
    把槽位拼回去（"上海2026年报名时间"）才检索得到。
    """
    if getattr(decision, "path", "") != "memory":
        return question
    slots = decision.slots
    parts: list[str] = []
    if slots.targets:
        target = slots.targets[0]
        if target.region:
            parts.append(target.region)
        if target.year:
            parts.append(f"{target.year}年")
    if slots.field:
        parts.append(slots.field)
    return "".join(parts) or question


def _remember(session, slots, answer_text: str) -> None:
    """把这一轮的实体记进会话；没有会话就什么都不做（评测与单轮调用不受影响）。"""
    if session is None:
        return
    try:
        session.update(slots, answer_text or "")
    except Exception:                                            # noqa: BLE001
        pass


def _table_result(question: str, slots, turn_id: str, rows: list[dict]) -> dict:
    """表格库的结构化答案（单库 / 多库同一份结构）。不产生 Evidence。"""
    if len(rows) == 1:
        row = rows[0]
        return {
            "tier": "L2", "reason": "表格结构化查询", "question": question,
            "answer": row["answer"], "evidence": [],
            "verdict": {"ok": True, "reasons": []},
            "kb_id": row["kb_id"], "kb_ids": [row["kb_id"]],
            "slots": asdict(slots), "turn_id": turn_id,
            "steps": [{"step": "table_query", "agent": "检索官",
                       "ms": 0.0, "ok": True}],
            "table": {"agg": row["agg"], "value": row["value"], "csv": row["csv"]},
        }
    return {
        "tier": "L2", "reason": "表格结构化查询（多库）", "question": question,
        "answer": "\n\n".join(f"【{row['kb_name']}】{row['answer']}" for row in rows),
        "evidence": [], "verdict": {"ok": True, "reasons": []},
        "kb_id": "+".join(row["kb_id"] for row in rows),
        "kb_ids": [row["kb_id"] for row in rows],
        "slots": asdict(slots), "turn_id": turn_id,
        "steps": [{"step": "table_query", "agent": "检索官", "ms": 0.0, "ok": True}
                  for _ in rows],
        "table": {"agg": rows[0]["agg"], "value": rows[0]["value"], "csv": rows[0]["csv"]},
        "tables": [{"kb_id": r["kb_id"], "kb_name": r["kb_name"], "agg": r["agg"],
                    "value": r["value"], "csv": r["csv"]} for r in rows],
    }


def answer(
    question: str,
    *,
    kb_id: str | None = None,
    kb_ids: list[str] | None = None,
    style: str = "",
    slots: IntentSlots | None = None,
    handlers: Mapping[str, Callable[..., Any]] | None = None,
    orchestrator: Orchestrator | None = None,
    session=None,
    user_id: str = "",
    entities: tuple[str, str] | None = None,
    web_presentation: bool = False,
) -> dict:
    """一条链路回答一个问题。返回可追溯的 dict（tier / steps / answer / evidence / verdict）。

    `user_id` 只用于缓存分区与日志归属（2026-11-23 用户隔离）：同机多人用时，
    缓存和记录都不能串号；单机不传就是空，行为与以前一致。

    `kb_ids`（2026-11-29 T4）：一次从多个库检索，结果 RRF 融合后统一重排；
    只传一个库时与以前逐字一致。`style`（T6）：回答风格档位，只追加在系统提示词尾部，
    同时进缓存 scope——同一句话换个风格不能直接命中旧答案。
    """
    _CURRENT_USER.set(user_id or "")
    orch = orchestrator or Orchestrator()
    started = time.perf_counter()
    turn_id = uuid.uuid4().hex[:12]
    cache_style = style + '|web-numbered-v1' if web_presentation else style
    kbs = _kb_list(kb_id, kb_ids)
    kb_key = _kb_key(kbs)

    slot_sources: dict[str, str] = {}
    effective = question
    if slots is None:
        from .intent import parse_rules

        decision = parse_rules(question)
        if session is not None:
            # M4：接住上一轮的实体（"那广东呢"）。消解失败会让 needs_clarify 保持为真。
            decision = session.resolve(decision)
            effective = _effective_question(question, decision)
        slots = decision.slots
        slot_sources = dict(getattr(decision, "slot_sources", {}) or {})

    route = orch.choose(slots)
    if route.tier == "L3" and slots.needs_clarify:
        clarify = {
            "tier": "L3",
            "reason": route.reason,
            "question": question,
            "steps": [],
            "clarify_question": slots.clarify_question,
            "kb_id": kb_key or "default",
            "kb_ids": [kb for kb in kbs if kb],
            "slots": asdict(slots),
            "turn_id": turn_id,
        }
        _log_turn(question, slots, slot_sources, route, "pass",
                  (time.perf_counter() - started) * 1000, kb_key, clarify, turn_id)
        return clarify

    # 表格库的结构化查询（2026-11-24；T4 多库规则）：
    # 表格库单独走受限聚合，**不参与向量融合**；其余库继续走 RAG，结果单独并入。
    table_rows: list[dict] = []
    if os.environ.get("RAGBOT_TABLE_AGENT", "1") != "0" and kbs != [""]:
        from .kb import find_kb as _find_kb

        for _kb in kbs:
            try:
                _meta = _find_kb(_kb)
            except Exception:                                    # noqa: BLE001
                _meta = None
            if _meta is None or getattr(_meta, "profile", "") != "tabular":
                continue
            from .table_route import answer_table

            _got = answer_table(_kb, question)
            if _got:
                table_rows.append({
                    "kb_id": _kb, "kb_name": _meta.display_name or _kb,
                    "answer": _got["answer"], "agg": _got.get("agg"),
                    "value": _got.get("value"), "csv": _got.get("csv"),
                })
    table_kb_ids = {row["kb_id"] for row in table_rows}
    run_kbs = [kb for kb in kbs if kb not in table_kb_ids]
    if table_rows and not run_kbs:
        _result = _table_result(question, slots, turn_id, table_rows)
        try:
            from .confidence import assess as _assess_confidence

            _result["confidence"] = _assess_confidence(_result)
        except Exception:                                        # noqa: BLE001
            pass
        _log_turn(question, slots, slot_sources, route, "pass",
                  (time.perf_counter() - started) * 1000, kb_key, _result, turn_id)
        return _result

    # 任意实体对比（I2，2026-11-24）：调用方显式给出两个实体时才走，
    # 不自动猜实体名——猜错比不答更糟。默认关，开：RAGBOT_ENTITY_COMPARE=1。
    # 只在单库时启用：跨库的实体对比没有共同口径，强行比会给出假结论。
    _pair = _compare_pair(entities, slots)
    _single_kb = kbs[0] if len(kbs) == 1 else None
    if (len(_pair) == 2 and _single_kb
            and os.environ.get("RAGBOT_ENTITY_COMPARE", "1") != "0"):
        from .entity_compare import answer as _entity_answer

        _got = _entity_answer(_single_kb, _pair[0], _pair[1], question=question,
                              require_dim=True)
        if _got:
            _result = {
                "tier": "L2", "reason": "任意实体对比", "question": question,
                "answer": _got["answer"], "evidence": _got.get("evidence") or [],
                "verdict": {"ok": True, "reasons": []},
                "kb_id": _single_kb, "slots": asdict(slots), "turn_id": turn_id,
                "steps": [{"step": "entity_compare", "agent": "抽取官",
                           "ms": 0.0, "ok": True}],
                "dimension": _got.get("dimension"),
                "table": _entity_table(_got),
            }
            try:
                from .confidence import assess as _assess_confidence

                _result["confidence"] = _assess_confidence(_result)
            except Exception:                                    # noqa: BLE001
                pass
            _log_turn(question, slots, slot_sources, route, "pass",
                      (time.perf_counter() - started) * 1000, _single_kb, _result, turn_id)
            return _result

    # 表格结果混在多库答案里时不能直接吃缓存：缓存里只有纯 RAG 的答案。
    hit = (_cache_get(effective, kb_key, style=cache_style)
           if (handlers is None or web_presentation) and not table_rows else None)
    if hit:
        replay = _replay(hit, question, slots, kb_key, turn_id, started, slot_sources, route)
        _remember(session, slots, replay.get("answer") or "")
        return replay

    _run_kb_id = (run_kbs[0] or None) if len(run_kbs) == 1 else None
    _run_kb_ids = run_kbs if len(run_kbs) > 1 else None
    active = (dict(handlers) if handlers is not None
              else build_default_handlers(_run_kb_id, _run_kb_ids, style=style))
    result = orch.run(effective, slots, handlers=active)

    # A1：默认 rule 什么都不做（结果与旧版逐字一致）；只有显式 llm 才额外提议
    # 一个 Plan，且只记录不执行。
    if _planner_mode() == "llm":
        _attach_planner_plan(result, effective, slots, orch)

    # 审校不过 → 按失败层分流回退（M1）：引文错回写作、没证据回检索、格子错回抽取。
    # 预算由 repair_loop.BUDGET 决定（L0=0 / L1=1 / L2=2 / L3=2），这里不再写第二套上限。
    from .repair_loop import decide as repair_decide

    # M2（第二形态）：**只在模型拒答时**问一句"该查什么"，然后补检索。
    # 第一形态把请求指令常驻在提示词里，实测 0 次触发、掉了 4 题——对正常答题有干扰。
    # 这一版不改主提示词，只在拒答那一刻多打一次电话，影响面被限制住。
    if _tool_request_enabled() and "retrieve" in active:
        _answer_now = (result.get("answer") or "").strip()
        _evidence_now = result.get("evidence") or []
        # 拒答就该问——尤其是"一条证据都没召回"那种（实测甘肃报名费就是这个形态）。
        # "是否规定"类题拒答往往是对的，跳过，省一次调用。
        if (any(mark in _answer_now for mark in ("无法回答", "资料中没有", "资料未提及", "未提及"))
                and getattr(slots, "intent", "") != "absent_check"):
            from .llm import chat_once as _ask
            from .tool_request import parse as _parse_tool, validate as _check_tool

            content = (
                "系统根据参考资料没能回答这个问题：" + question + chr(10) * 2
                + "如果换一种检索说法还有可能找到依据，请只输出一个 JSON 代码块："
                + chr(10)
                + '{"tool":"retrieve","args":{"query":"<要查的具体说法>"}}'
                + chr(10)
                + "如果你判断资料里确实没有相关内容，只输出 NONE。"
            )
            reply = _ask([{"role": "user", "content": content}])
            request = _parse_tool(reply)
            if request is None:
                # 模型经常直接吐裸 JSON 而不加 ```json 围栏；只在这一个形态下补围栏，
                # 不放松解析器本身的"唯一代码块"约束。
                bare = reply.strip()
                if bare.startswith("{") and bare.endswith("}"):
                    request = _parse_tool("```json" + chr(10) + bare + chr(10) + "```")
            if request is not None and not _check_tool(request):
                query = request.args["query"]
                # 已有证据时保持原范围重检：放宽地区只用来救「过滤成空」，
                # 不能把国考问题带到别的省（T6 真实问法暴露的错地区）。
                retry_slots = slots if _evidence_now else _relaxed_slots(slots)
                if retry_slots is not slots:
                    result["filters_relaxed"] = True
                more = active["retrieve"](query, retry_slots, dict(result))
                result["evidence"] = _merge_evidence(_evidence_now, more)
                result["tool_calls"] = _MAX_TOOL_CALLS
                result.setdefault("trace", []).append({
                    "step": "tool_request", "agent": "写作官", "ms": 0.0,
                    "tool": request.tool, "query": query, "added": len(more), "ok": True,
                })
                result["answer"] = _strip_tool_block(
                    active["generate"](question, slots, result))

    verdict = result.get("verdict")
    rounds = 0
    while (isinstance(verdict, Verdict) and not verdict.ok
           and "generate" in active and "verify" in active):
        evidence_now = result.get("evidence") or []
        decision = repair_decide(verdict, round_index=rounds,
                                 tier=route.tier, evidence_n=len(evidence_now))
        result.setdefault("trace", []).append({
            "step": "repair_decision", "agent": "编排", "ms": 0.0, "round": rounds,
            "action": decision.action, "reason": decision.reason,
            # A4：失败层要落在这一步上，轨迹页才能按 citation/refusal/… 着色
            "layer": getattr(verdict, "layer", ""), "ok": True,
        })
        if decision.action == "stop":
            break
        context = dict(result)
        context["verdict"] = verdict
        if decision.action == "retrieve" and "retrieve" in active:
            # 已知最有效的"换一种查法"：去掉地区/年度约束重检（过滤把库过滤空是本项目踩过的坑）。
            relaxed = _relaxed_slots(slots)
            if relaxed is not slots:
                result["filters_relaxed"] = True
            context["evidence"] = _merge_evidence(
                evidence_now, active["retrieve"](question, relaxed, context))
            result["evidence"] = context["evidence"]
        elif decision.action == "extract" and "extract" in active:
            result["cells"] = active["extract"](question, slots, context)
            context["cells"] = result["cells"]
        result["answer"] = active["generate"](question, slots, context)
        verdict = active["verify"](question, slots, {**result, "verdict": verdict})
        result["verdict"] = verdict
        rounds += 1

    # 同一批证据下重写过一次仍拒答：接受拒答，不把它记成失败（也允许缓存）。
    if (isinstance(verdict, Verdict) and not verdict.ok
            and getattr(verdict, "layer", "") == "refusal"
            and (result.get("evidence") or []) and rounds > 0
            and _is_refusal_text(result.get("answer") or "")):
        result["refusal_accepted"] = True
        result.setdefault("trace", []).append({
            "step": "refusal_accepted", "agent": "编排", "ms": 0.0, "ok": True,
            "reason": "同一批证据下重写过一次仍拒答：接受",
        })
        verdict = Verdict(ok=True, layer="", reasons=["接受拒答：同一批证据下连续拒答"])
        result["verdict"] = verdict

    # 逐字题：多智能体链路也要走一遍引用修复，否则答案会是转述/拒答。
    from .verbatim import is_verbatim, repair

    if is_verbatim(question):
        fixed, meta = repair(question, result.get("answer") or "",
                             result.get("evidence") or [])
        if meta:
            result["answer"] = fixed
            result.setdefault("trace", []).append(
                {"step": "verbatim_repair", "agent": "写作官", "ms": 0.0, "ok": True}
            )

    # 空证据兜底：不把没有依据的模型输出交给用户（表格结果单独算，不算空证据）。
    _empty_evidence_refusal(result, has_table=bool(table_rows))

    # 与 pipeline.ask 保持同一份契约：evidence 必须是 dict（评测器/Cache/手机端都要读）。
    evidence = result.get("evidence")
    if isinstance(evidence, list):
        from .pipeline import _evidence_dict

        result["evidence"] = [h if isinstance(h, dict) else _evidence_dict(h) for h in evidence]
    verdict = result.get("verdict")
    if verdict is not None and not isinstance(verdict, dict):
        result["verdict"] = asdict(verdict)

    # 表格库的结果单独并入（T4）：不参与向量融合，也不进证据、不计置信度。
    if table_rows:
        prefix = "\n\n".join(f"【{row['kb_name']}】{row['answer']}" for row in table_rows)
        result["answer"] = prefix + "\n\n" + (result.get("answer") or "")
        result["tables"] = [{"kb_id": r["kb_id"], "kb_name": r["kb_name"],
                             "agg": r["agg"], "value": r["value"], "csv": r["csv"]}
                            for r in table_rows]
        result.setdefault("trace", []).append(
            {"step": "table_query", "agent": "检索官", "ms": 0.0, "ok": True})

    result["answer"] = _strip_evidence_echo(result.get("answer") or "")
    result.update({"kb_id": kb_key or "default",
                   "kb_ids": [kb for kb in kbs if kb],
                   "slots": asdict(slots), "turn_id": turn_id})
    try:
        from .confidence import assess as _assess_confidence

        result["confidence"] = _assess_confidence(result)
    except Exception:                                            # noqa: BLE001
        pass
    verdict = result.get("verdict") or {}
    judged = "pass" if (verdict.get("ok", True) if isinstance(verdict, dict) else True) else "fail"
    # 拒答不进缓存：拒答只要 2–3 秒，缓存它反而会让「改了拒答说法」永远生效不了，
    # 而且用户补了资料（语料 sha 变了）本来就该重算。
    _answer_now = (result.get("answer") or "").strip()
    _refused_now = any(mark in _answer_now for mark in _REFUSAL_MARKS)
    if judged == "pass" and _answer_now and not _refused_now:
        _cache_put(effective, kb_key, result, style=cache_style)
    _log_turn(question, slots, slot_sources, route, judged,
              (time.perf_counter() - started) * 1000, kb_key, result, turn_id)
    _remember(session, slots, result.get("answer") or "")
    # D3 表格渲染：对比题的逐格结果直接出表（tabular 链路已有自己的表，不覆盖）
    if not result.get("table"):
        table = _compare_table(result.get("cells"), result.get("evidence"), getattr(slots, "targets", None))
        if table:
            result["table"] = table
    return result


def answer_stream(question: str, *, kb_id: str | None = None,
                  kb_ids: list[str] | None = None, style: str = "",
                  session=None, user_id: str = ""):
    """界面用的流式版本：先一个字一个字吐，最后给完整结果。

    产出 `(event, payload)`：
        "stage"   某一步开始了（payload 是中文步骤名）
        "token"   一段答案文本
        "replace" 需要整段替换（审校不通过改写 / 逐字修复）
        "final"   完整 result（与 answer() 同结构）

    只走默认链路；评测与测试仍用 answer()，保证口径不变。
    """
    from .intent import parse_rules
    from .llm import chat_stream, chat_once

    _CURRENT_USER.set(user_id or "")
    started = time.perf_counter()
    turn_id = uuid.uuid4().hex[:12]
    kbs = _kb_list(kb_id, kb_ids)
    kb_key = _kb_key(kbs)
    orch = Orchestrator()
    decision = parse_rules(question)
    effective = question
    if session is not None:
        decision = session.resolve(decision)
        effective = _effective_question(question, decision)
    slots = decision.slots
    slot_sources = dict(getattr(decision, "slot_sources", {}) or {})
    route = orch.choose(slots)
    steps: list[dict] = []

    if route.tier == "L3" and slots.needs_clarify:
        clarify = {"tier": "L3", "reason": route.reason, "question": question,
                   "steps": [], "clarify_question": slots.clarify_question,
                   "kb_id": kb_key or "default", "kb_ids": [k for k in kbs if k],
                   "slots": asdict(slots), "turn_id": turn_id}
        _log_turn(question, slots, slot_sources, route, "pass",
                  (time.perf_counter() - started) * 1000, kb_key, clarify, turn_id)
        yield "final", clarify
        return

    hit = _cache_get(question, kb_key, style=style)
    if hit:
        replay = _replay(hit, question, slots, kb_key, turn_id, started, slot_sources, route)
        yield "token", replay.get("answer") or ""
        yield "final", replay
        return

    yield "stage", "检索证据"
    mark = time.perf_counter()
    evidence = _retrieve_evidence(effective, slots, kb_id, kb_ids)
    steps.append({"step": "retrieve", "agent": "检索官",
                  "ms": round((time.perf_counter() - mark) * 1000, 1), "ok": bool(evidence)})

    cells: list = []
    if route.tier == "L2" and getattr(slots, "intent", "") == "compare":
        yield "stage", "抽取要点"
        mark = time.perf_counter()
        try:
            cells = _extract_cells(question, slots, {"evidence": evidence})
        except Exception:                                        # noqa: BLE001
            cells = []
        steps.append({"step": "extract", "agent": "抽取官",
                      "ms": round((time.perf_counter() - mark) * 1000, 1), "ok": bool(cells)})

    yield "stage", "生成答案"
    mark = time.perf_counter()
    if getattr(slots, "intent", "") == "version_diff":
        messages = _version_messages(effective, evidence)
    else:
        from .pipeline import _build_messages, style_directive

        system = _system_template(kb_id)
        suffix = style_directive(style)
        if suffix:
            from .pipeline import _QA_SYSTEM

            system = (system or _QA_SYSTEM) + "\n\n" + suffix
        messages = _build_messages(effective, evidence, system)
        if cells:
            rows = [f"{getattr(c, 'region', '')}：{getattr(c, 'value', None) or '资料未提及'}"
                    for c in cells]
            messages.append({"role": "user",
                             "content": "已抽取的结构化结果：" + chr(10).join(rows)})
            if len(cells) > 1:
                messages.append({"role": "user",
                                 "content": "请分别写出各地区的结果，并明确判断它们是否相同。"})

    pieces: list[str] = []
    first_token_at = None
    for piece in chat_stream(messages):
        if piece:
            if first_token_at is None:
                first_token_at = time.perf_counter() - mark
            pieces.append(piece)
            yield "token", piece
    raw_text = "".join(pieces)
    answer_text = _strip_citation_template(raw_text)
    if answer_text != raw_text:
        # 流式已经吐出去的字要能收回来，否则界面上会留着模板占位符
        yield "replace", answer_text
    steps.append({"step": "generate", "agent": "写作官",
                  "ms": round((time.perf_counter() - mark) * 1000, 1), "ok": bool(answer_text)})

    yield "stage", "审校"
    mark = time.perf_counter()
    verdict = _verify(question, slots, {"answer": answer_text, "evidence": evidence})
    # 与 answer() 同一套回退规则：按失败层分流，预算由 repair_loop 决定。
    from .repair_loop import decide as repair_decide

    rounds = 0
    while not verdict.ok:
        decision = repair_decide(verdict, round_index=rounds,
                                 tier=route.tier, evidence_n=len(evidence))
        steps.append({"step": "repair_decision", "agent": "编排", "ms": 0.0,
                      "round": rounds, "action": decision.action,
                      "reason": decision.reason,
                      "layer": getattr(verdict, "layer", ""), "ok": True})
        if decision.action == "stop":
            break
        if decision.action == "retrieve":
            yield "stage", "补充检索"
            evidence = _merge_evidence(
                evidence, _retrieve_evidence(question, _relaxed_slots(slots),
                                             kb_id, kb_ids))
        elif decision.action == "extract":
            yield "stage", "重新抽取"
            try:
                cells = _extract_cells(question, slots, {"evidence": evidence})
            except Exception:                                    # noqa: BLE001
                cells = []
        yield "stage", "重新生成"
        fixed = _generate(question, slots, {"evidence": evidence, "cells": cells,
                                            "verdict": verdict}, kb_id, style=style)
        if fixed and fixed.strip():
            answer_text = fixed
            yield "replace", answer_text
        verdict = _verify(question, slots, {"answer": answer_text, "evidence": evidence})
        rounds += 1
    steps.append({"step": "verify", "agent": "审校官",
                  "ms": round((time.perf_counter() - mark) * 1000, 1), "ok": bool(verdict.ok)})

    # 同一批证据下重写过一次仍拒答：接受拒答（与 answer() 同一口径）。
    refusal_accepted = False
    if (not verdict.ok and getattr(verdict, "layer", "") == "refusal"
            and evidence and rounds > 0 and _is_refusal_text(answer_text)):
        refusal_accepted = True
        verdict = Verdict(ok=True, layer="", reasons=["接受拒答：同一批证据下连续拒答"])
        steps.append({"step": "refusal_accepted", "agent": "编排", "ms": 0.0,
                      "ok": True, "reason": "同一批证据下重写过一次仍拒答：接受"})

    from .verbatim import is_verbatim, repair

    if is_verbatim(question):
        fixed, meta = repair(question, answer_text, evidence)
        if meta and fixed and fixed != answer_text:
            answer_text = fixed
            yield "replace", answer_text
            steps.append({"step": "verbatim_repair", "agent": "写作官", "ms": 0.0, "ok": True})

    answer_text = _strip_evidence_echo(answer_text)

    # 空证据兜底：与 answer() 同一口径，最终只给固定拒答。
    if not evidence and not cells and not _is_refusal_text(answer_text) and answer_text.strip():
        answer_text = _FIXED_REFUSAL
        yield "replace", answer_text
        verdict = Verdict(ok=False, layer="citation", reasons=["证据为空：固定拒答"])
        steps.append({"step": "empty_context_guard", "agent": "编排", "ms": 0.0,
                      "ok": True, "reason": "证据为空：固定拒答，不采用模型自由发挥"})

    from .pipeline import _evidence_dict

    result = {
        "tier": route.tier,
        "reason": route.reason,
        "question": question,
        "steps": steps,
        "answer": answer_text,
        "evidence": [h if isinstance(h, dict) else _evidence_dict(h) for h in evidence],
        "verdict": asdict(verdict) if not isinstance(verdict, dict) else verdict,
        "kb_id": kb_key or "default",
        "kb_ids": [kb for kb in kbs if kb],
        "slots": asdict(slots),
        "turn_id": turn_id,
        "trace": steps,
        "refusal_accepted": refusal_accepted,
        "first_token_ms": round((first_token_at or 0) * 1000, 1),
    }
    try:
        from .confidence import assess as _assess_confidence

        result["confidence"] = _assess_confidence(result)
    except Exception:                                            # noqa: BLE001
        pass
    judged = "pass" if result["verdict"].get("ok", True) else "fail"
    _remember(session, slots, result.get("answer") or "")
    if judged == "pass" and (result.get("answer") or "").strip():
        _cache_put(question, kb_key, result, style=style)
    _log_turn(question, slots, slot_sources, route, judged,
              (time.perf_counter() - started) * 1000, kb_key, result, turn_id)
    yield "final", result


__all__ = ["answer", "answer_stream", "build_default_handlers"]
