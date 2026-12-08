# -*- coding: utf-8 -*-
"""对比格确定性兜底：模型说「未提及」时，按题面字段锚点从原文取日期/比例/人数。

为什么要有：
  2027 语料的对比题里，原文明明在检索结果里（国考笔试时间、广东招录 10293 名、
  上海/江苏 3∶1），单元格模型仍返回 answerable=false。对比链路的短板不是"模型不会"，
  是"格子没抽出来"。这里用确定性规则补。

规矩（抽错比未提及更糟）：
  · 只认**题面字段锚点后面紧跟**的值（锚点后 14 字内必须出现年份/比例/数字）
  · 日期问「截止/最晚/最迟」时取区间末端，否则取起点
  · 题面问比例就只找比例；找不到返回 None，不拿日期凑
  · 返回命中的片段 id，供引用

实测（零 API，用保存的 retrieved_hits）：
  132 留出集 5 个空格子修好 4 个、0 个抽错；369 开发集 1 个修好、0 个抽错。
"""
from __future__ import annotations

import re

_FIELDS = ('公共科目笔试', '笔试', '缴费', '报名', '面试', '准考证', '成绩', '资格初审', '体检')
_DATE = re.compile(r'(\d{4})年(\d{1,2})月(\d{1,2})日')
_RANGE = re.compile(
    r'(\d{4})年(\d{1,2})月(\d{1,2})日[^。]{0,10}?[—\-至到~～]\s*'
    r'(?:(\d{4})年)?(\d{1,2})月(\d{1,2})日'
)
_RATIO = re.compile(r'(\d+)\s*[:∶:]\s*(\d+)')
_END_WORDS = ('截止', '最晚', '最迟')
_AGE_CAP = re.compile(r'(\d{2})\s*周岁以下')
_AGE_SPECIAL = ('放宽', '应届', '博士', '硕士', '定向', '特殊', '村干部', '优秀', '服务基层',
                '残疾人', '退役', '辅警', '人民警察')


def _compact(text) -> str:
    return re.sub(r'\s+', '', text or '')


def _date(y, m, d) -> str:
    return f'{y}-{int(m):02d}-{int(d):02d}'


def _field(hit, name, default=None):
    return hit.get(name, default) if isinstance(hit, dict) else getattr(hit, name, default)


def date_value(question: str, hits):
    """返回 (YYYY-MM-DD, (片段id,))；取不到返回 None。"""
    end = any(word in question for word in _END_WORDS)
    for field in _FIELDS:
        if field not in question:
            continue
        for anchor in (field + '时间', field + '截止', field):
            for hit in hits:
                text = _compact(_field(hit, 'text', ''))
                pos = text.find(anchor)
                while pos >= 0:
                    tail = text[pos + len(anchor):pos + len(anchor) + 14]
                    if not re.match(r'[为是]?[：:]?\s*\d{4}年', tail):
                        pos = text.find(anchor, pos + 1)
                        continue
                    window = text[pos:pos + 70]
                    match = _RANGE.search(window)
                    if match:
                        y, m1, d1, y2, m2, d2 = match.groups()
                        start, stop = _date(y, m1, d1), _date(y2 or y, m2, d2)
                        return (stop if end else start), (_field(hit, 'id'),)
                    match = _DATE.search(window)
                    if match:
                        return _date(*match.groups()), (_field(hit, 'id'),)
                    pos = text.find(anchor, pos + 1)
    return None


def ratio_value(question: str, hits):
    for hit in hits:
        text = _compact(_field(hit, 'text', ''))
        for match in _RATIO.finditer(text):
            near = text[max(0, match.start() - 40):match.end() + 20]
            if any(word in near for word in ('比例', '面试', '拟录用')):
                return f'{match.group(1)}:{match.group(2)}', (_field(hit, 'id'),)
    return None


def count_value(question: str, hits):
    patterns = (r'计划招[考录][^。]{0,30}?(\d+)\s*名',
                r'(?:考试录用|招[考录])[^。]{0,30}?(\d+)\s*名')
    for hit in hits:
        text = _compact(_field(hit, 'text', ''))
        for pattern in patterns:
            match = re.search(pattern, text)
            if match:
                return match.group(1) + '名', (_field(hit, 'id'),)
    return None


def age_value(question: str, hits):
    """问一般报考者的年龄上限时取「NN周岁以下」。

    跳过放宽/应届/定向等特殊条款，也跳过「报考…职位的，」条件句：
    特殊群体的年龄不能顶一般上限（辽宁 35/40、天津 38/43 都是这么错的）。
    """
    if not any(word in question for word in ('年龄', '周岁')):
        return None
    if any(word in question for word in ('下限', '以上')):
        return None
    if any(word in question for word in _AGE_SPECIAL):
        return None
    for hit in hits:
        text = _compact(_field(hit, 'text', ''))
        for match in _AGE_CAP.finditer(text):
            head = text[max(0, match.start() - 30):match.start()]
            if any(word in head for word in _AGE_SPECIAL):
                continue
            if re.search(r'报考[^，。；]{0,20}职位[^，。；]{0,6}的[，,]', head):
                continue
            return f'{match.group(1)}周岁以下', (_field(hit, 'id'),)
    return None


def fallback_value(question: str, hits):
    """返回 (值, (片段id,))；题面没问这几类、或取不到，返回 None。"""
    if '比例' in question:
        return ratio_value(question, hits)
    if '人数' in question or '多少名' in question:
        return count_value(question, hits)
    if any(word in question for word in ('日期', '哪天', '何日', '时间')):
        return date_value(question, hits)
    if any(word in question for word in ('年龄', '周岁')):
        return age_value(question, hits)
    return None


_STOP = set("的 了 和 与 及 或 对 在 中 上 下 是 为 有 无 不 将 把 被 由 从 到 按 根据 关于 "
            "分别 多少 哪一天 什么 是否 相同 公告 年度 规定".split())


def anchored_query(question: str) -> str:
    """把题面压成实词串，用于第一次检索没覆盖到字段时补一次召回。"""
    import re as _re
    try:
        import jieba
    except Exception:
        return ""
    text = _re.sub(r"【[^】]*】", "", question or "")
    text = _re.sub(r"20\d{2}", "", text)
    words = [w for w in jieba.lcut(text)
             if len(w) >= 2 and w not in _STOP and _re.search(r"[一-鿿]", w)]
    return " ".join(dict.fromkeys(words))


def with_unit(question: str, value: str, unit: str | None = None):
    """人数题的裸数字补量词：江苏格子抽回「8149」、表里也写「8149」，
    判据要「8149名」，两边对不上。只补人数，其它维度不动。"""
    value = (value or '').strip()
    if value and ('人数' in question or '多少名' in question) and re.fullmatch(r'\d+', value):
        return value + '名', unit or '名'
    return value, unit
