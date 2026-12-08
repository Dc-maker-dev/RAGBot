"""跨地区对比：每个地区独立检索、独立抽取，再确定性合并。

模型只负责从一个地区的候选片段中抽取单元格；跨地区排列和数值差由
Python 完成，避免一个省的证据被另一个省复用。
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace
from typing import Callable, Iterable

from .config import COMPARE_STRATEGY, COMPARE_TOP_K
from .compare_scope import select_year
from .evidence import count_errors, date_value_errors, unsupported_numbers
from .llm import chat_once
from .compare_fallback import anchored_query, fallback_value, with_unit
from .extract_fix import fallback_value_v2
from .retrievers import Hit, retrieve
from .store import get_all_docs
from .time_derivation import TimeDerivation, derive_duration


CELL_SYSTEM = """你是政策资料字段抽取器。你只能依据给出的单一地区资料，回答原问题中与该地区有关的一个单元格。

必须只输出一个 JSON 对象，不要 Markdown，不要补充解释：
{
  "answerable": true,
  "value": "简短、可独立阅读的原文结论",
  "numeric_value": null,
  "unit": null,
  "items": [],
  "source_ids": ["片段ID"]
}

规则：
1. 资料不足时输出 {"answerable": false, "value": null, "numeric_value": null, "unit": null, "source_ids": []}。
2. value 中的数字必须逐字来自资料；不得使用常识补齐。
3. numeric_value 只在资料明确给出一个可比较的核心数值时填写，否则为 null。
4. source_ids 只能填写资料中出现的 SOURCE_ID，至少一个；不得引用其他地区。
5. 不做跨地区比较，不计算差值。
6. 先识别问题所问的准确维度，不要被相邻概念带偏。“行测模块构成”应找“行政职业能力测验包括/主要包括哪些部分”，不能拿“笔试有哪些科目”代替。
7. 问题未限定特殊人群或职位时，必须回答资料标成“一般、通常、原则上”的默认规则。所谓“年龄上限”不是所有例外数字中的数学最大值；放宽条件只能补充，不能替代一般值。
8. 同一地区资料列出多个特殊职位、非标准科目或适用条件时，value 必须把资料明确给出的相关项及条件全部保留，不得只挑看起来最接近的一项。
9. value 是并列集合时，把每个原子项同时写入 items；普通数值或单一结论时 items 为 []。
10. 问题问的是日期、时点（哪一天、几月几日、截止时间）时，numeric_value 与 unit 必须为 null；只有问题问的是可比较的数量（人数、分数、时长、比例、倍数）时才填，且必须逐字来自资料。
"""


@dataclass(frozen=True)
class CellDraft:
    """模型抽取的候选单元格，尚未通过来源校验。"""

    value: str | None
    unit: str | None
    numeric_value: float | None
    source_ids: tuple[str, ...]
    items: tuple[str, ...] = ()


@dataclass(frozen=True)
class CompareCell:
    region: str
    dimension: str
    value: str | None
    unit: str | None
    numeric_value: float | None
    source_ids: tuple[str, ...]
    evidence_status: str
    hits: tuple[Hit, ...]
    elapsed: float
    error: str | None
    items: tuple[str, ...] = ()
    validation_errors: tuple[str, ...] = ()
    retrieved_hits: tuple[Hit, ...] = ()
    derivation: TimeDerivation | None = None
    selected_year: int | None = None
    rebound_from: tuple[str, ...] = ()


@dataclass(frozen=True)
class NumericDifference:
    left_region: str
    right_region: str
    value: float
    unit: str


@dataclass(frozen=True)
class SetComparison:
    left_region: str
    right_region: str
    left_only: tuple[str, ...]
    right_only: tuple[str, ...]
    common: tuple[str, ...]


@dataclass(frozen=True)
class CompareResult:
    question: str
    cells: tuple[CompareCell, ...]
    difference: NumericDifference | None
    set_comparison: SetComparison | None = None


def _context(hits: Iterable[Hit]) -> str:
    parts = []
    for hit in hits:
        parts.append(
            f"SOURCE_ID: {hit.id}\n"
            f"地区: {hit.region}\n年度: {hit.year}\n文件: {hit.source}\n"
            f"位置: {hit.section}\n正文: {hit.text}"
        )
    return "\n\n".join(parts)


def _parse_json_object(raw: str) -> dict:
    """容忍模型偶尔包上的代码围栏，但拒绝没有完整对象的输出。"""
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("单元格输出不是 JSON 对象")
    value = json.loads(text[start:end + 1])
    if not isinstance(value, dict):
        raise ValueError("单元格输出必须是 JSON 对象")
    return value


def _split_items(value: str) -> tuple[str, ...]:
    """把政策原文中的并列项拆开，同时保持原始顺序。"""
    cleaned = value.strip().strip("。；;：:")
    parts = re.split(r"[、，,；;]|(?:以及|和|及)", cleaned)
    return tuple(dict.fromkeys(part.strip(" 《》\t") for part in parts if part.strip(" 《》\t")))


def _rule_cell(question: str, hits: list[Hit]) -> CellDraft | None:
    """对结构稳定的集合字段优先做原文抽取，避免模型把相邻概念混在一起。"""
    if "行测" in question and any(marker in question for marker in ("模块", "部分", "构成")):
        pattern = re.compile(
            r"[《]?行政职业能力测验[》]?(?:主要)?包括(.{2,160}?)(?:等?部分|[。；])"
        )
        for hit in hits:
            text = re.sub(r"\s+", "", hit.text)
            match = pattern.search(text)
            if not match:
                continue
            raw = match.group(1).rstrip("等")
            items = _split_items(raw)
            if items:
                return CellDraft("、".join(items), None, None, (hit.id,), items)

    if any(marker in question for marker in ("加试科目", "申论以外", "非标准科目")):
        found: list[str] = []
        source_ids: list[str] = []
        patterns = (
            re.compile(r"只参加(.{1,40}?)一科考试"),
            re.compile(r"还需参加(.{1,40}?)考试"),
            re.compile(r"加考《([^》]+)》"),
        )
        for hit in hits:
            text = re.sub(r"\s+", "", hit.text)
            hit_found = []
            for pattern in patterns:
                hit_found.extend(match.strip("《》 ") for match in pattern.findall(text))
            for item in hit_found:
                if item and item not in found:
                    found.append(item)
            if hit_found and hit.id not in source_ids:
                source_ids.append(hit.id)
        if found and source_ids:
            items = tuple(found)
            return CellDraft("、".join(items), None, None, tuple(source_ids), items)
    return None


_FB_DATE = re.compile(r'\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日')
# 问句里的字段词，用来给日期定锚：锚点附近的日期才算本格答案。
_FB_FIELDS = ('笔试', '面试', '报名', '缴费', '准考证', '资格复审', '体检', '考察', '公示',
              '考试', '成绩', '体能测评', '资格初审')


def _fallback_cell(question: str, region: str, hits: list[Hit]) -> CellDraft | None:
    """模型说"资料未提及"时的确定性兜底。

    只在**字段锚点唯一**时取值：同一锚点附近出现两个及以上不同日期，一律放弃——
    抽错比"未提及"更糟（广东公告里同段常有多日期）。
    """
    # 只在问日期时兜底：问比例/权重/人数的题，日期一概不碰（否则会塞进不相干的日期）。
    if any(k in question for k in ('比例', '权重', '占比', '百分', '人数', '多少个', '几名')):
        return None
    if not any(k in question for k in ('日期', '哪天', '何日', '几月几日', '时间')):
        return None
    fields = [f for f in _FB_FIELDS if f in question]
    if not fields:
        return None
    text = re.sub(r'\s+', '', ''.join(h.text for h in hits))
    for field in fields:
        near: dict[str, int] = {}
        for m in re.finditer(re.escape(field), text):
            window = text[m.start():m.start() + 60]
            for d in _FB_DATE.finditer(window):
                near.setdefault(d.group(0), m.start())
        if len(near) == 1:
            value = next(iter(near))
            return CellDraft(value, None, None, (hits[0].id,), ())
    return None


def extract_cell(question: str, region: str, hits: list[Hit]) -> CellDraft:
    """让模型只看一个地区的资料，并抽取结构化单元格。"""
    if rule_draft := _rule_cell(question, hits):
        return normalize_cell_draft(question, rule_draft)

    # T2：同字段多值（百分比 / 比例）先走「按题面主体锚定」的确定性抽取。
    # 第九批 4 道对比题错在"把决定权先交给模型"，模型抽到同公告里另一个值；
    # 锚定版能确定时（不唯一会返回 None）就用它，不再让模型猜。
    if anchored := fallback_value_v2(question, hits):
        value, source_ids = anchored
        return normalize_cell_draft(
            question, CellDraft(value, None, None, source_ids, ()))

    raw = chat_once(
        [
            {"role": "system", "content": CELL_SYSTEM},
            {
                "role": "user",
                "content": (
                    f"目标地区：{region}\n原问题：{question}\n\n"
                    f"该地区候选资料：\n{_context(hits)}"
                ),
            },
        ]
    )
    data = _parse_json_object(raw)
    if data.get("answerable") is not True:
        # 模型抽不出来时，先试确定性兜底；兜底也定不了才判"未提及"。
        # 规则兜底只认题面锚点后面紧跟的值（日期/比例/人数），取不到就不猜。
        if rule := fallback_value(question, hits):
            value, source_ids = rule
            return normalize_cell_draft(
                question, CellDraft(value, None, None, source_ids, ()))
        if fallback := _fallback_cell(question, region, hits):
            return fallback
        return CellDraft(None, None, None, ())

    value = data.get("value")
    if not isinstance(value, str) or not value.strip():
        return CellDraft(None, None, None, ())

    unit = data.get("unit")
    unit = unit.strip() if isinstance(unit, str) and unit.strip() else None
    numeric = data.get("numeric_value")
    if isinstance(numeric, bool) or not isinstance(numeric, (int, float)):
        numeric = None
    source_ids = data.get("source_ids")
    if not isinstance(source_ids, list):
        source_ids = []
    refs = tuple(dict.fromkeys(str(item) for item in source_ids if item))
    items = data.get("items")
    if not isinstance(items, list):
        items = []
    clean_items = tuple(
        dict.fromkeys(item.strip() for item in items if isinstance(item, str) and item.strip())
    )
    return normalize_cell_draft(question, CellDraft(
        value.strip(), unit, float(numeric) if numeric is not None else None,
        refs, clean_items,
    ))


_CN_DIGITS = dict(zip("一二两三四五六七八九", (1, 2, 2, 3, 4, 5, 6, 7, 8, 9)))
_CN_COUNT = re.compile(r"(?<![零〇一二两三四五六七八九十百千万\d])"
                       r"([一二两三四五六七八九]?十[一二两三四五六七八九]?|[一二两三四五六七八九])"
                       r"\s*([套类种科项])")


def _chinese_counts(value: str) -> tuple[tuple[str, int, str], ...]:
    counts = []
    for match in _CN_COUNT.finditer(value):
        word, unit = match.groups()
        if "十" in word:
            left, right = word.split("十")
            number = (_CN_DIGITS.get(left, 1) * 10 + _CN_DIGITS.get(right, 0))
        else:
            number = _CN_DIGITS[word]
        counts.append((match[0], number, unit))
    return tuple(counts)


def _default_unit(question: str) -> str | None:
    units = []
    if any(w in question for w in ("时限", "时长", "多少分钟", "多长时间")):
        units.append("分钟")
    if "满分" in question:
        units.append("分")
    if "年龄" in question:
        units.append("周岁")
    if any(w in question for w in ("招录", "招考", "招聘")) and any(
            w in question for w in ("人数", "规模", "多少人", "多少名")):
        units.append("名")
    if "试卷" in question and any(w in question for w in ("几类", "几套", "多少类", "多少套")):
        units.append("套")
    return units[0] if len(set(units)) == 1 else None


def normalize_cell_draft(question: str, draft: CellDraft) -> CellDraft:
    """仅归一抽取槽位；矛盾数值留给校验拒绝，不用数值重写原文。"""
    if not draft.value:
        return draft
    value, draft_unit = with_unit(question, draft.value, draft.unit)
    if draft_unit != draft.unit:
        draft = replace(draft, unit=draft_unit)
    counts = _chinese_counts(value)
    numeric = draft.numeric_value
    if numeric is None and counts and len({c[1] for c in counts}) == 1:
        numeric = counts[0][1]
    unit = draft.unit
    if not unit and numeric is not None:
        unit = counts[0][2] if counts and len({c[2] for c in counts}) == 1 else _default_unit(question)
    # 只去单位后的句尾限定词；不删除前缀中的应届、职位等条件。
    if unit:
        value = re.sub(rf"(?<={re.escape(unit)})(?:以上|以下|以内|左右|上下)[。.]?$", "", value)
    return replace(draft, value=value, unit=unit, numeric_value=numeric)


def _postprocess_unit(question: str) -> str | None:
    mappings = ((('分钟', '时限', '时长', '多久', '多长时间'), '分钟'),
                (('满分', '分值', '多少分', '几分'), '分'),
                (('人数', '多少人', '招录'), '人'), (('比例',), '%'),
                (('几倍', '多少倍'), '倍'))
    for words, unit in mappings:
        if any(word in question for word in words):
            return unit
    return None


def _postprocess_cell_draft(question: str, draft: CellDraft) -> CellDraft:
    """只归一引用ID并回填原值已有的数值槽；仍须通过全部证据门禁。"""
    prefix = re.compile(r'^\s*SOURCE_ID\s*[:：]\s*', re.IGNORECASE)
    draft = replace(draft, source_ids=tuple(
        prefix.sub('', sid, count=1).strip() if prefix.match(sid) else sid
        for sid in draft.source_ids))
    value = (draft.value or '').strip()
    calendar_clock = (r'\d{4}\s*年|\d{1,2}\s*月\s*\d{1,2}\s*日|'
                      r'\d{4}[-.]\d{1,2}[-.]\d{1,2}|\d{1,2}[:：︰]\d{2}')
    if (not value or re.search(calendar_clock, value)
            or any(word in question for word in ('日期', '时点', '哪一天', '几月几日', '截止时间', '月日'))):
        return draft
    numeric, unit = draft.numeric_value, draft.unit
    number = r'\d+(?:\.\d+)?'
    units = ('分钟', '分', '小时', '人', '名', '个', '项', '倍', '%', '天', '日', '年', '个月', '周岁', '元')
    match = re.fullmatch(r'(' + number + r')\s*(' + '|'.join(map(re.escape, units)) + r')', value)
    if numeric is None:
        if match:
            numeric, unit = float(match[1]), unit or match[2]
        elif re.fullmatch(number, value) and (inferred := _postprocess_unit(question)):
            numeric, unit = float(value), unit or inferred
    elif not unit:
        unit = _postprocess_unit(question)
    return replace(draft, numeric_value=numeric, unit=unit)


def _numeric_difference(cells: list[CompareCell]) -> NumericDifference | None:
    """只对两个同单位、都有明确数值的单元格计算差值。"""
    if len(cells) != 2 or any(c.evidence_status not in {"supported", "derived"} for c in cells):
        return None
    left, right = cells
    if left.numeric_value is None or right.numeric_value is None:
        return None
    if not left.unit or left.unit != right.unit:
        return None
    return NumericDifference(
        left_region=left.region,
        right_region=right.region,
        value=abs(left.numeric_value - right.numeric_value),
        unit=left.unit,
    )


def _item_key(value: str) -> str:
    return re.sub(r"[\s《》“”‘’、，,。；;：:]", "", value)


def _validate_cell_draft(draft: CellDraft, hits: tuple[Hit, ...]) -> tuple[str, ...]:
    """只用 draft 实际绑定的片段校验数字、数量和集合项。"""
    if not draft.value:
        return ()
    errors = list(count_errors(draft.value))
    date_errors = date_value_errors(draft.value, hits)
    if date_errors is None:
        bad_numbers = unsupported_numbers(draft.value, hits)
        if bad_numbers:
            errors.append("数字未在对应引用中出现：" + "、".join(bad_numbers))
    else:
        errors.extend(date_errors)
    if draft.numeric_value is not None:
        number = draft.numeric_value
        if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number):
            errors.append("numeric_value 必须为有限数值")
        else:
            token = f"{int(number)}" if float(number).is_integer() else str(number)
            chinese = [word for word, count, _unit in _chinese_counts(draft.value) if count == number]
            quoted_chinese = any(word in hit.text for word in chinese for hit in hits)
            in_value = bool(re.search(rf"(?<![\d.]){re.escape(token)}(?![\d.])", draft.value))
            if not in_value and not quoted_chinese:
                errors.append(f"numeric_value 与 value 不一致：{token}")
            if unsupported_numbers(token, hits) and not quoted_chinese:
                errors.append(f"numeric_value 未在对应引用中出现：{token}")
    evidence_text = _item_key("\n".join(hit.text for hit in hits))
    for item in draft.items:
        key = _item_key(item)
        if key and key not in evidence_text:
            errors.append(f"集合项未在对应引用中出现：{item}")
    return tuple(dict.fromkeys(errors))


# 只有"值没出现在被引片段里"这一类错误允许重绑；其它错误（跨地区、
# 数值与 value 自相矛盾、集合项解析失败）一律保持原样。
GROUNDING_ERROR_PREFIXES = (
    "数字未在对应引用中出现",
    "日期未在对应引用正文中出现",
    "集合项未在对应引用中出现",
    "numeric_value 未在对应引用中出现",
)


def _is_grounding_error(errors: tuple[str, ...]) -> bool:
    return bool(errors) and all(err.startswith(GROUNDING_ERROR_PREFIXES) for err in errors)


def _rebind_cell_draft(
    draft: CellDraft, hits: tuple[Hit, ...], bound_hits: tuple[Hit, ...],
    region: str,
) -> tuple[CellDraft, str | None]:
    """引用绑定修正：值本身没问题、只是指错了片段时，把引用改绑到同一地区检索
    结果中真正含该值的那一片。

    机制层面的约束（不是针对某道题）：
      1. 只在"对齐校验失败且失败原因全部属于 grounding 类"时触发；
      2. 候选片段必须单独就能让同一份 draft 通过整套校验，不放松任何判据；
      3. 候选范围严格限于该地区本次检索到的 hits，不允许跨地区取证据；
      4. 优先选完整包含 value 的片段，其次取检索名次更靠前的；
      5. 找不到合格片段就原样返回，错误照旧上报。
    """
    errors = _validate_cell_draft(draft, bound_hits)
    if not _is_grounding_error(errors):
        return draft, None
    value_key = _item_key(draft.value or "")
    best: tuple[tuple[bool, int], Hit] | None = None
    for hit in hits:
        if hit.region != region or not hit.text or _validate_cell_draft(draft, (hit,)):
            continue
        score = (bool(value_key) and value_key in _item_key(hit.text), -hit.rank)
        if best is None or score > best[0]:
            best = (score, hit)
    if best is None:
        return draft, None
    hit = best[1]
    ids = (hit.id,) + tuple(sid for sid in draft.source_ids if sid != hit.id)
    return replace(draft, source_ids=ids), hit.id


def _validate_cell_scope(
    draft: CellDraft, region: str, regions: Iterable[str],
) -> tuple[str, ...]:
    """单格只陈述本地区字段；有单位时必须提供有限数值。"""
    errors = []
    names = dict.fromkeys((*regions, "广东", "湖北", "福建", "山东", "江苏"))
    for name in names:
        if name and name != region and name in (draft.value or ""):
            errors.append(f"单格值含其他地区名：{name}")
    number = draft.numeric_value
    if draft.unit and (isinstance(number, bool) or not isinstance(number, (int, float))
                       or not math.isfinite(number)):
        errors.append("声明了单位但没有有效数值")
    return tuple(errors)


_SET_SEPARATOR = re.compile(r"[、，,；;和与及]")


def _derive_items_from_value(value: str | None) -> tuple[str, ...]:
    """抽取器只给了并列成句的 value、没写 items 时，按并列分隔符把它还原成集合项。

    只接受"整段就是一个并列清单"的值：出现句号、分号说明是叙述句，不在此列。
    """
    text = str(value or "").strip().rstrip("。")
    if not text or "。" in text or "；" in text:
        return ()
    parts = [part.strip() for part in _SET_SEPARATOR.split(text) if part.strip()]
    return tuple(parts) if len(parts) >= 2 else ()


def _set_comparison(cells: list[CompareCell]) -> SetComparison | None:
    """只在两格都由证据支持、且能确定集合项时做确定性集合运算。"""
    if len(cells) != 2 or any(c.evidence_status != "supported" for c in cells):
        return None
    items = [c.items or _derive_items_from_value(c.value) for c in cells]
    if not all(items):
        return None
    left, right = cells
    left_map = {_item_key(item): item for item in items[0]}
    right_map = {_item_key(item): item for item in items[1]}
    common_keys = left_map.keys() & right_map.keys()
    left_only = tuple(item for key, item in left_map.items() if key not in right_map)
    right_only = tuple(item for key, item in right_map.items() if key not in left_map)
    common = tuple(item for key, item in left_map.items() if key in common_keys)
    return SetComparison(
        left.region, right.region, left_only, right_only, common,
    )


def compare_regions(
    question: str,
    regions: Iterable[str],
    *,
    year: int | None = None,
    year_min: int | None = None,
    sources: list[str] | None = None,
    k: int = COMPARE_TOP_K,
    strategy: str = COMPARE_STRATEGY,
    extractor: Callable[[str, str, list[Hit]], CellDraft] = extract_cell,
    allow_time_derivation: bool = False,
    on_recovery: Callable[[], None] | None = None,
) -> CompareResult:
    """按输入顺序逐地区检索；任何跨地区候选都在生成前被丢弃。"""
    ordered = tuple(dict.fromkeys(regions))
    if len(ordered) < 2:
        raise ValueError("跨地区对比至少需要两个不同地区")

    question_years = tuple(dict.fromkeys(int(y) for y in re.findall(r"20\d{2}", question)))
    if len(question_years) > 1:
        raise ValueError("单格对比不支持多个年度，请分别指定单一年度")
    if year is not None and question_years and year != question_years[0]:
        raise ValueError("问题年度与精确年度参数冲突")
    explicit_year = year if year is not None else (question_years[0] if question_years else None)
    # 稳定字段读本地字段陈述选年；时效字段仍取最新，不从金标推测年度。
    docs = get_all_docs() if explicit_year is None else ()
    years = {region: explicit_year if explicit_year is not None else
             select_year(question, docs, region=region, year_min=year_min, sources=sources).year
             for region in ordered}

    cells: list[CompareCell] = []
    for region in ordered:
        selected_year = years[region]
        try:
            raw_hits, elapsed = retrieve(
                strategy,
                question,
                k=k,
                region=region,
                year=selected_year,
                year_min=year_min,
                sources=sources,
            )
        except Exception as exc:
            cells.append(
                CompareCell(
                    region, question, None, None, None, (), "error", (), 0.0,
                    f"{type(exc).__name__}: {exc}",
                )
            )
            continue
        # 即使底层检索器将来回归，也不允许别的地区进入该单元格生成上下文。
        hits = [hit for hit in raw_hits if hit.region == region
                and (selected_year is None or hit.year == selected_year)
                and (selected_year is not None or year_min is None or hit.year >= year_min)
                and (sources is None or hit.source in sources)]
        if not hits:
            cells.append(
                CompareCell(region, question, None, None, None, (), "missing", (), elapsed, None)
            )
            continue

        # 独立类型只接显式许可字段，不替模型草稿的任意数字开绿灯。
        derivable = [h for h in hits if (year is None or h.year == year)
                     and (year is not None or year_min is None or h.year >= year_min)
                     and (sources is None or h.source in sources)]
        derivation = derive_duration(question, derivable, region=region, year=year,
                                     enabled=allow_time_derivation)
        if derivation is not None:
            ids = tuple(dict.fromkeys(e.source_id for e in derivation.evidence))
            bound = tuple(h for h in hits if h.id in ids)
            cells.append(CompareCell(
                region, question, f"程序推导：{derivation.value}分钟", "分钟",
                derivation.value, ids, "derived", bound, elapsed, None,
                retrieved_hits=tuple(hits), derivation=derivation,
            ))
            continue

        try:
            draft = normalize_cell_draft(question, _postprocess_cell_draft(
                question, extractor(question, region, hits)))
        except Exception as exc:  # 单格失败不能让其他地区的结果一起丢失
            cells.append(
                CompareCell(
                    region, question, None, None, None, (), "error", (), elapsed,
                    f"{type(exc).__name__}: {exc}",
                    retrieved_hits=tuple(hits),
                )
            )
            continue

        cited = {hit.id: (hit.text or '') for hit in hits if hit.id}
        grounded = bool(draft.value) and (
            not draft.source_ids
            or any(str(draft.value) in cited.get(sid, '') for sid in draft.source_ids))
        if not draft.value or not grounded:
            # 第一次检索没覆盖到该字段（或值不在所引正文里）时，用题面实词补一次召回再抽；
            # 仍抽不出才判「未提及」（第八批西藏报名时间/青海面试比例就是这么漏的）。
            anchored = anchored_query(question)
            if anchored:
                try:
                    if on_recovery is not None:
                        on_recovery()  # 让预算账本把这当成一次显式尝试，不是隐藏重试
                    more, extra = retrieve(strategy, anchored, k=max(k, 8), region=region,
                                           year=selected_year, year_min=year_min,
                                           sources=sources)
                    more = [hit for hit in more if hit.region == region
                            and (selected_year is None or hit.year == selected_year)
                            and (sources is None or hit.source in sources)]
                    if more and [hit.id for hit in more] != [hit.id for hit in hits]:
                        retry = normalize_cell_draft(question, _postprocess_cell_draft(
                            question, extractor(question, region, more)))
                        if retry.value:
                            draft, hits, elapsed = retry, more, elapsed + extra
                except Exception:
                    pass

        by_id = {hit.id: hit for hit in hits if hit.id}
        source_ids = tuple(sid for sid in draft.source_ids if sid in by_id)
        bound_hits = tuple(by_id[sid] for sid in source_ids)
        validation_errors = []
        invalid_ids = tuple(sid for sid in draft.source_ids if sid not in by_id)
        if invalid_ids:
            validation_errors.append("引用 ID 不在本地区候选：" + "、".join(invalid_ids))
        validation_errors.extend(_validate_cell_draft(draft, bound_hits))
        rebound_from: tuple[str, ...] = ()
        if validation_errors and not invalid_ids:
            rebound, rebound_id = _rebind_cell_draft(
                draft, tuple(hits), bound_hits, region)
            if rebound_id is not None:
                draft = rebound
                rebound_from = source_ids
                source_ids = tuple(sid for sid in draft.source_ids if sid in by_id)
                bound_hits = tuple(by_id[sid] for sid in source_ids)
                validation_errors = list(_validate_cell_draft(draft, bound_hits))
        validation_errors.extend(_validate_cell_scope(draft, region, ordered))
        supported = bool(draft.value and source_ids and not validation_errors)
        status = "supported" if supported else (
            "unsupported" if draft.value else "missing"
        )
        cells.append(
            CompareCell(
                region=region,
                dimension=question,
                value=draft.value if supported else None,
                unit=draft.unit if supported else None,
                numeric_value=draft.numeric_value if supported else None,
                source_ids=source_ids if supported else (),
                evidence_status=status,
                hits=bound_hits if supported else (),
                elapsed=elapsed,
                error=None,
                items=draft.items if supported else (),
                validation_errors=tuple(validation_errors),
                retrieved_hits=tuple(hits),
                selected_year=selected_year,
                rebound_from=rebound_from,
            )
        )

    cells = [replace(cell, selected_year=years[cell.region]) for cell in cells]
    return CompareResult(
        question, tuple(cells), _numeric_difference(cells), _set_comparison(cells)
    )


def format_compare_year_notice(result: CompareResult) -> str:
    """独立范围说明，不把档案年份塞进字段值或冒充官方字段。"""
    years = [f"{cell.region}{cell.selected_year}年" for cell in result.cells if cell.selected_year]
    return "资料年度：" + "、".join(years) + "。" if years else ""


def format_compare_markdown(result: CompareResult, question: str | None = None) -> str:
    """只做确定性排版，不让模型二次概括或改写数值。"""
    lines = ["已按地区独立检索，结果如下：", "", "| 地区 | 结果 | 证据 |", "|---|---|---|"]
    for cell in result.cells:
        fallback = {
            "missing": "资料未提及",
            "unsupported": "证据校验未通过",
            "error": "处理失败，请重试",
        }.get(cell.evidence_status, "资料未提及")
        value = (cell.value or fallback).replace("|", "\\|").replace("\n", " ")
        evidence = "、".join(hit.source for hit in cell.hits) or "—"
        lines.append(f"| {cell.region} | {value} | {evidence} |")
    if notice := format_compare_year_notice(result):
        lines.extend(["", notice])
    for cell in result.cells:
        if cell.derivation:
            lines.extend(["", f"{cell.region}受控推导（非原文直接值）：{cell.derivation.formula}"])
            lines.extend(f"> {entry.quote}" for entry in cell.derivation.evidence)
        elif any(c.derivation for c in result.cells) and cell.value and cell.hits:
            lines.extend(["", f"{cell.region}已校验引用原文："])
            lines.extend(f"> {hit.text}" for hit in cell.hits)
    if result.difference:
        diff = result.difference
        number = f"{diff.value:g}"
        lines.extend(
            [
                "",
                f"程序计算差值：{diff.left_region}与{diff.right_region}相差 **{number}{diff.unit}**。",
            ]
        )
    if result.set_comparison:
        compared = result.set_comparison
        details = []
        if compared.left_only:
            details.append(f"{compared.left_region}独有：{'、'.join(compared.left_only)}")
        if compared.right_only:
            details.append(f"{compared.right_region}独有：{'、'.join(compared.right_only)}")
        if compared.common:
            details.append(f"共同项：{'、'.join(compared.common)}")
        if details:
            lines.extend(["", "程序集合对比：" + "；".join(details) + "。"])
    text = "\n".join(lines)
    if question is not None:
        from .compare_render import render_plain

        conclusion = render_plain(result, question)
        if notice := format_compare_year_notice(result):
            conclusion += "\n" + notice
        text += "\n\n结论：" + conclusion
    return text
