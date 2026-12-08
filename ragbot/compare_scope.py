"""跨地区比较的字段敏感选年；只选资料年度，不生成字段答案。"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Iterable


@dataclass(frozen=True)
class YearSelection:
    year: int | None
    field: str | None
    policy: str
    field_doc_ids: tuple[str, ...] = ()


def stable_field(question: str) -> str | None:
    # 混合时效信息不回看旧年；不能因顺带出现“科目”等词放松人数/年龄。
    if any(w in question for w in ('年龄', '时限', '时长', '时间', '日期', '报名',
                                   '费用', '收费', '人数', '规模', '多少人', '多少名')):
        return None
    fields = []
    if any(w in question for w in ('行测', '行政职业能力测验')) and any(
            w in question for w in ('模块', '部分', '构成')):
        fields.append('modules')
    if any(w in question for w in ('科目', '申论以外')):
        fields.append('subjects')
    if any(w in question for w in ('题型', '试题类型')):
        fields.append('question_type')
    if '满分' in question:
        fields.append('score')
    return fields[0] if len(fields) == 1 else None


def _subject(question: str) -> str | None:
    subjects = []
    if '行测' in question or '行政职业能力测验' in question:
        subjects.append('行政职业能力测验')
    if '申论' in question:
        subjects.append('申论')
    return subjects[0] if len(subjects) == 1 else None


def contains_field(text: str, field: str, question: str) -> bool:
    """识别字段陈述而非单个关键词；窄规则不等同语义核验。"""
    text = re.sub(r'\s+|[《》]', '', text)
    subject = _subject(question)
    if field == 'modules':
        return bool(re.search(r'行政职业能力测验(?:主要)?包括.{2,160}?(?:等?部分|[。；])', text))
    if field == 'subjects':
        if any(w in question for w in ('加试', '申论以外', '非标准')):
            return bool(re.search(r'只参加.{1,40}?一科考试|还需参加.{1,40}?考试|加考.{1,40}?考试', text))
        return bool(re.search(r'(?:考试科目|笔试科目|公共科目笔试|公共科目)(?:为|包括|分为|是).{2,160}', text))
    if field == 'question_type':
        prefix = re.escape(subject) if subject else r'(?:行政职业能力测验|申论|试题类型|题型)'
        return bool(re.search(prefix + r'[^。；]{0,25}?(?:为|采用|采取|属于)[^。；]{0,8}?'
                              r'(?:客观|主观|主、客观)[^。；]{0,6}?(?:试题|试卷|题型|题)', text))
    if field == 'score':
        prefix = re.escape(subject) + r'[^。；]{0,90}?' if subject else ''
        return bool(re.search(prefix + r'满分(?:为|是)?[0-9一二两三四五六七八九十百]+分', text))
    raise ValueError('未知稳定字段')


def select_year(question: str, docs: Iterable, *, region: str,
                year_min: int | None = None, sources: list[str] | None = None) -> YearSelection:
    scoped = [d for d in docs if d.region == region and d.year
              and (year_min is None or d.year >= year_min)
              and (sources is None or d.source in sources)]
    latest = max((d.year for d in scoped), default=None)
    field = stable_field(question)
    if field is None:
        return YearSelection(latest, None, 'latest_allowed')
    matches = [d for d in scoped if contains_field(d.text, field, question)]
    if not matches:
        return YearSelection(latest, field, 'latest_allowed_no_field_statement')
    selected = max(d.year for d in matches)
    return YearSelection(selected, field, 'latest_with_field',
                         tuple(sorted(d.id for d in matches if d.year == selected)))
