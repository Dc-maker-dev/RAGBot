"""Claim 级证据契约：结构化生成、引用绑定与确定性校验。"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date
from typing import Iterable

from .llm import chat_once
from .retrievers import Hit


# ⚠️ 关于「特殊适用对象」那一条为什么不在 Prompt 里（2026-09-26 实测）
#
# v2 曾在硬性规则里加过一条：
#   「问题未点明特殊对象时，优先回答一般条件；不得把放宽条件的最大值当作普通上限。
#     若引用特殊条件，Claim 必须保留对应学历、职位等适用对象。」
#
# **已删除。** 原因是它误伤无关题型，且安全收益本来就是门禁在做：
#   · 同一道「湖北省考行测的试题类型怎么表述」，检索 hit 完全相同：
#       有这条 → 三遍都答成「试题类型包括判断推理、图形推理…」（错）
#       删掉   → 三遍都答「试题类型为客观性试题」（对）
#     把措辞收窄成「只管报考资格类问题」也照样答错 —— 只要提及就会干扰。
#   · 而它本来想防的年龄题泄漏，由下面 applicability_errors() **确定性门禁**兜住了：
#     模型仍会写「年龄上限 43 周岁」，但 quote 里带着「放宽/应届硕士」标记，
#     门禁直接把这条 Claim 隔离成拒答，43/40 不会展示出来。
#
# 所以：**适用对象的要求在门禁里，不在 Prompt 里。** 改这段 Prompt 前先看
# experiments/results/PLUS_B3_实验九_证据契约.md 的 v3b 那一节。
EVIDENCE_SYSTEM = """你是政策资料证据抽取器。只能依据给出的候选片段回答，并且只输出一个 JSON 对象。

Schema：
{
  "answerable": true,
  "claims": [
    {
      "text": "一个可独立核验的事实，不要把多个事实塞在一起",
      "claim_type": "fact | number | comparison",
      "evidence": [
        {"source_id": "候选中的 SOURCE_ID", "quote": "从该片段逐字复制的最短支持原文"}
      ]
    }
  ],
  "missing": [],
  "refusal_reason": null
}

硬性规则：
1. 每个事实 Claim 必须绑定至少一条 evidence；source_id 只能来自候选。
2. quote 必须是对应片段中的连续原文，不得改写；数字、单位、年份必须保留原文形式。
3. 一条 Claim 只表达一个核心事实。比较 Claim 必须分别引用涉及的不同地区。
4. 不确定是否完整时，不得使用“全部、完整、仅有”等绝对表述。
5. 资料不足时输出 answerable=false、claims=[]，并填写 refusal_reason；绝不猜测。
6. 不要输出 Markdown、代码围栏或 JSON 之外的解释。
"""


@dataclass(frozen=True)
class EvidenceRef:
    source_id: str
    quote: str


@dataclass(frozen=True)
class Claim:
    text: str
    evidence: tuple[EvidenceRef, ...]
    claim_type: str = "fact"

    @property
    def source_ids(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(ref.source_id for ref in self.evidence))


@dataclass(frozen=True)
class EvidenceAnswer:
    answerable: bool
    claims: tuple[Claim, ...]
    missing: tuple[str, ...] = ()
    refusal_reason: str | None = None


@dataclass(frozen=True)
class ClaimCheck:
    claim: Claim
    valid: bool
    errors: tuple[str, ...]
    hits: tuple[Hit, ...]


@dataclass(frozen=True)
class EvidenceResult:
    answer: EvidenceAnswer
    checks: tuple[ClaimCheck, ...]
    raw_output: str = ""
    parse_error: str | None = None

    @property
    def accepted(self) -> tuple[ClaimCheck, ...]:
        return tuple(check for check in self.checks if check.valid)

    @property
    def rejected(self) -> tuple[ClaimCheck, ...]:
        return tuple(check for check in self.checks if not check.valid)


@dataclass(frozen=True)
class EvidenceScope:
    region: str | None = None
    year: int | None = None
    year_min: int | None = None
    exam_level: str = "未知"


def _parse_json_object(raw: str) -> dict:
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("证据契约输出不是 JSON 对象")
    value = json.loads(text[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("证据契约顶层必须是 JSON 对象")
    return value


def parse_evidence_answer(raw: str) -> EvidenceAnswer:
    data = _parse_json_object(raw)
    answerable = data.get("answerable") is True
    raw_claims = data.get("claims", [])
    if not isinstance(raw_claims, list):
        raise ValueError("claims 必须是列表")
    claims = []
    for index, row in enumerate(raw_claims, 1):
        if not isinstance(row, dict):
            raise ValueError(f"第 {index} 个 Claim 不是对象")
        text = row.get("text")
        claim_type = row.get("claim_type", "fact")
        evidence = row.get("evidence", [])
        if not isinstance(text, str) or not text.strip():
            raise ValueError(f"第 {index} 个 Claim 缺少 text")
        if claim_type not in {"fact", "number", "comparison", "refusal"}:
            raise ValueError(f"第 {index} 个 Claim 类型不合法：{claim_type}")
        if not isinstance(evidence, list):
            raise ValueError(f"第 {index} 个 Claim 的 evidence 必须是列表")
        refs = []
        for item in evidence:
            if not isinstance(item, dict):
                continue
            source_id, quote = item.get("source_id"), item.get("quote")
            if isinstance(source_id, str) and source_id and isinstance(quote, str) and quote.strip():
                refs.append(EvidenceRef(source_id, quote.strip()))
        claims.append(Claim(text.strip(), tuple(refs), claim_type))

    missing = data.get("missing", [])
    if not isinstance(missing, list):
        missing = []
    refusal = data.get("refusal_reason")
    refusal = refusal.strip() if isinstance(refusal, str) and refusal.strip() else None
    if answerable and not claims:
        raise ValueError("answerable=true 时至少需要一个 Claim")
    if not answerable:
        claims = []
    return EvidenceAnswer(
        answerable=answerable,
        claims=tuple(claims),
        missing=tuple(str(item).strip() for item in missing if str(item).strip()),
        refusal_reason=refusal,
    )


def _compact(value: str) -> str:
    return re.sub(r"\s+", "", value)


def extract_numbers(value: str) -> tuple[str, ...]:
    """只提取两位以上或含小数的数字，跳过普通列表序号。"""
    return tuple(dict.fromkeys(re.findall(r"(?<!\d)\d{2,}(?:\.\d+)?(?!\d)", value)))


def unsupported_numbers(value: str, hits: Iterable[Hit]) -> tuple[str, ...]:
    materials = []
    for hit in hits:
        materials.extend((hit.text, hit.source, str(hit.year), hit.section))
    corpus = "\n".join(materials)
    unsupported = []
    for number in extract_numbers(value):
        if not re.search(rf"(?<!\d){re.escape(number)}(?!\d)", corpus):
            unsupported.append(number)
    return tuple(unsupported)


_DATE_EVIDENCE = re.compile(
    r"(?<!\d)(?:(?P<y>\d{4})(?P<sep>[-.])(?P<m>\d{1,2})(?P=sep)(?P<d>\d{1,2})(?!\d)"
    r"|(?:(?P<cy>\d{4})年)?(?P<cm>\d{1,2})月(?P<cd>\d{1,2})日)"
)


def _evidence_date(match) -> tuple[int | None, int, int] | None:
    year = match["y"] or match["cy"]
    year = int(year) if year else None
    month, day = int(match["m"] or match["cm"]), int(match["d"] or match["cd"])
    try:
        date(year if year is not None else 2000, month, day)
    except ValueError:
        return None
    return year, month, day


def date_value_errors(value: str, hits: Iterable[Hit]) -> tuple[str, ...] | None:
    """单一日期值只与绑定正文中的完整日期比较；None表示沿用非日期校验。"""
    match = _DATE_EVIDENCE.fullmatch(_compact(value).rstrip("。."))
    if match is None:
        return None
    wanted = _evidence_date(match)
    if wanted is None:
        return ("日期值不是有效日期：" + value,)
    for hit in hits:
        for candidate in _DATE_EVIDENCE.finditer(_compact(hit.text)):
            observed = _evidence_date(candidate)
            if (observed and observed[1:] == wanted[1:]
                    and (wanted[0] is None or observed[0] == wanted[0])):
                return ()
    return ("日期未在对应引用正文中出现：" + value,)


_CN_NUMBERS = {
    "一": 1, "两": 2, "二": 2, "三": 3, "四": 4, "五": 5,
    "六": 6, "七": 7, "八": 8, "九": 9, "十": 10,
}


def count_errors(value: str) -> tuple[str, ...]:
    errors = []
    pattern = r"共(?:有|考|计|为|分)?\s*([一二两三四五六七八九十\d]+)\s*(?:个|项|种|类|部分)"
    for match in re.finditer(pattern, value):
        token = match.group(1)
        claimed = int(token) if token.isdigit() else _CN_NUMBERS.get(token)
        if not claimed:
            continue
        tail = re.sub(r"^\s*(?:部分|方面|个|项|种|类)?\s*[。，,：:]?\s*", "", value[match.end():])
        tail = re.split(r"[。；\n]", tail)[0]
        items = [item.strip() for item in re.split(r"[、，,]|(?:以及|和|及)", tail) if len(item.strip()) >= 2]
        if len(items) >= 3 and len(items) != claimed:
            errors.append(f"数量声明为 {claimed}，实际列出 {len(items)} 项")
    return tuple(errors)


_APPLICABILITY_MARKERS = (
    "放宽", "应届硕士", "博士研究生", "法官助理", "检察官助理",
    "人民警察", "司法警察", "特殊职位", "特警",
)

# ---------- 完整性门禁的两个词表 ----------
#
# 【它在防什么】
#   防模型把**非穷尽的列举**说成**穷尽的**。
#   原文写"包括 A、B"，模型答"全部是 A 和 B" —— 原文并不支持这个加强的断言。
#
# 【⚠️ 为什么"包括"不在表里】（2026-09-26 修）
#   "包括"只是中性引出列举，**它不承诺穷尽**，拿它当穷尽词是误伤。
#   症状：问"湖北省考行测的试题类型"，模型照原文口径答
#        "试题类型包括客观性试题" —— 三遍全被拦掉、退化成拒答。
#   只有下面这些词才是真的在宣称"列举已穷尽"。
EXHAUSTIVE_MARKERS = ("全部", "完整", "仅有", "均为", "分为", "只有", "所有")

# 【为什么锚点表和 markers 要分开写】
#   claim 用了"全部"，原文可能写"均为" —— 意思一样，只是用词不同，
#   不该因为用词不同就判不通过。
#
# 【⚠️ 这张表必须覆盖 EXHAUSTIVE_MARKERS 的每一个词】
#   v2 的隐蔽 bug：markers 里有"完整"，锚点表里却没有 —— 结果是
#   **claim 和原文用同一个词**都会被判"缺少锚点"，只要出现就必然误拦。
#   这条不变式由 tests/test_evidence.py 的 test_anchor_table_covers_every_exhaustive_marker 锁住。
EXHAUSTIVE_ANCHORS = ("全部", "完整", "仅有", "仅为", "均为", "分为", "只有", "仅", "均", "所有")


def applicability_errors(claim: Claim) -> tuple[str, ...]:
    """阻止把只适用于特殊对象的数字改写成普通条件。"""
    errors = []
    for number in extract_numbers(claim.text):
        pattern = re.compile(rf"(?<![0-9.]){re.escape(number)}(?![0-9.])")
        qualified: set[str] = set()
        has_unqualified_support = False
        for ref in claim.evidence:
            for match in pattern.finditer(ref.quote):
                boundary = max(
                    ref.quote.rfind(mark, 0, match.start())
                    for mark in ("。", "；", ";", "\n")
                )
                prefix = ref.quote[boundary + 1:match.start()]
                markers = {marker for marker in _APPLICABILITY_MARKERS if marker in prefix}
                if markers:
                    qualified.update(markers)
                else:
                    has_unqualified_support = True
        if qualified and not has_unqualified_support:
            subject_markers = qualified - {"放宽"}
            preserved = "放宽" in claim.text or any(marker in claim.text for marker in subject_markers)
            if not preserved:
                errors.append(
                    f"数字 {number} 的特殊适用对象未在 Claim 中保留："
                    + "、".join(sorted(qualified))
                )
    return tuple(errors)


def _quote_is_supported(quote: str, hit: Hit) -> bool:
    return bool(_compact(quote)) and _compact(quote) in _compact(hit.text)


def validate_claim(claim: Claim, candidates: Iterable[Hit], scope: EvidenceScope) -> ClaimCheck:
    by_id = {hit.id: hit for hit in candidates if hit.id}
    errors: list[str] = []
    bound_hits: list[Hit] = []
    if not claim.evidence:
        errors.append("Claim 没有绑定证据")
    for ref in claim.evidence:
        hit = by_id.get(ref.source_id)
        if hit is None:
            errors.append(f"引用 ID 不在本次候选：{ref.source_id}")
            continue
        if hit not in bound_hits:
            bound_hits.append(hit)
        if not _quote_is_supported(ref.quote, hit):
            errors.append(f"引用原文不是片段逐字子串：{ref.source_id}")
        if scope.region and hit.region != scope.region:
            errors.append(f"引用地区 {hit.region} 与范围 {scope.region} 不一致")
        if scope.year and hit.year != scope.year:
            errors.append(f"引用年度 {hit.year} 与精确年度 {scope.year} 不一致")
        if scope.year_min and hit.year < scope.year_min:
            errors.append(f"引用年度 {hit.year} 早于下限 {scope.year_min}")
        if scope.exam_level == "国考" and hit.region != "国考":
            errors.append("国考 Claim 引用了省考片段")

    bad_numbers = unsupported_numbers(claim.text, bound_hits)
    if bad_numbers:
        errors.append("数字未在对应引用中出现：" + "、".join(bad_numbers))
    errors.extend(count_errors(claim.text))
    errors.extend(applicability_errors(claim))

    if claim.claim_type == "comparison":
        regions = {hit.region for hit in bound_hits if hit.region}
        if len(regions) < 2:
            errors.append("比较 Claim 缺少两个独立地区证据")

    if any(marker in claim.text for marker in EXHAUSTIVE_MARKERS):
        quotes = "\n".join(ref.quote for ref in claim.evidence)
        if not any(anchor in quotes for anchor in EXHAUSTIVE_ANCHORS):
            errors.append("完整性表述缺少同义原文锚点")

    return ClaimCheck(claim, not errors, tuple(dict.fromkeys(errors)), tuple(bound_hits))


def validate_evidence_answer(
    answer: EvidenceAnswer, candidates: Iterable[Hit], scope: EvidenceScope,
) -> EvidenceResult:
    hits = tuple(candidates)
    checks = tuple(validate_claim(claim, hits, scope) for claim in answer.claims)
    return EvidenceResult(answer, checks)


def _context(hits: Iterable[Hit]) -> str:
    return "\n\n".join(
        f"SOURCE_ID: {hit.id}\n地区: {hit.region}\n年度: {hit.year}\n文件: {hit.source}\n"
        f"位置: {hit.section}\n正文: {hit.text}"
        for hit in hits
    )


def generate_evidence_answer(
    question: str,
    hits: Iterable[Hit],
    scope: EvidenceScope,
    *,
    generator=chat_once,
) -> EvidenceResult:
    candidates = tuple(hits)
    raw = generator([
        {"role": "system", "content": EVIDENCE_SYSTEM},
        {"role": "user", "content": f"问题：{question}\n\n候选资料：\n{_context(candidates)}"},
    ])
    try:
        answer = parse_evidence_answer(raw)
    except Exception as exc:
        fallback = EvidenceAnswer(False, (), refusal_reason="模型输出未通过结构化解析")
        return EvidenceResult(fallback, (), raw_output=raw, parse_error=f"{type(exc).__name__}: {exc}")
    validated = validate_evidence_answer(answer, candidates, scope)
    return EvidenceResult(answer, validated.checks, raw_output=raw)


def format_evidence_answer(result: EvidenceResult) -> str:
    if result.accepted:
        lines = []
        for check in result.accepted:
            rank_by_id = {hit.id: hit.rank for hit in check.hits}
            refs = " ".join(f"[{rank_by_id[source_id]}]" for source_id in check.claim.source_ids)
            lines.append(f"- {check.claim.text} {refs}".rstrip())
        if result.rejected:
            lines.extend(("", f"⚠️ {len(result.rejected)} 条结论因证据校验未通过，已隔离。"))
        if result.answer.missing:
            lines.extend(("", "资料未提及：" + "、".join(result.answer.missing)))
        return "\n".join(lines)
    reason = result.answer.refusal_reason or "现有证据不足以形成可验证结论"
    if result.parse_error:
        reason = "模型输出未通过证据契约解析"
    return f"根据现有资料，我无法可靠回答这个问题。原因：{reason}。"


def claim_metrics(result: EvidenceResult) -> dict[str, float | int]:
    total = len(result.checks)
    cited = sum(bool(check.claim.evidence) for check in result.checks)
    valid = len(result.accepted)
    valid_ids = sum(
        bool(check.claim.evidence)
        and not any(error.startswith("引用 ID 不在本次候选") for error in check.errors)
        for check in result.checks
    )
    return {
        "claim_count": total,
        "accepted_claims": valid,
        "rejected_claims": len(result.rejected),
        "citation_validity": valid_ids / total if total else 1.0,
        "citation_correctness": valid / total if total else 1.0,
        "citation_completeness": cited / total if total else 1.0,
        "claim_precision": valid / total if total else 1.0,
        "json_parse_ok": int(result.parse_error is None),
    }
