# -*- coding: utf-8 -*-
"""字段索引：从文本里抽出「字段名 → 值 + 偏移」。

为什么要有（2026-11-24）：
    对比题和版本题的两次试验都撞在同一堵墙上——关键词命中不等于这一段里有**值**。
    没有字段索引，每次出题都要现场猜一遍，猜不中就废一次调用。

做法：
    用一组窄正则，只抽「值看得见」的字段；抽不到就返回空，不猜。
    抽出来的东西带原文偏移，方便回查，也方便以后直接用偏移做锚点。

2026-11-24 扩容（H7）：
    从 9 类扩到 25 类，日期类支持「至/到/—」区间和「X月X日」简写；
    仍然是「字段词 + 具体值」才算命中，宁缺毋滥。
"""
from __future__ import annotations

import re

_DATE = r"\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日"
_SPAN = _DATE + r"(?:\s*[至到\-—~]\s*(?:\d{4}\s*年\s*)?(?:\d{1,2}\s*月\s*)?\d{1,2}\s*日)?"
_NUM = r"\d+(?:\.\d+)?\s*(?:元|分|人|名|个|天|日|年|个月|%|％)?"

_PATTERNS: dict[str, re.Pattern] = {
    "报名时间": re.compile(r"报名(?:时间|日期|时间安排)?[^。；]{0,18}?(" + _SPAN + r")"),
    "笔试时间": re.compile(r"笔试(?:时间|日期)?[^。；]{0,18}?(" + _SPAN + r")"),
    "面试时间": re.compile(r"面试(?:时间|日期)?[^。；]{0,18}?(" + _SPAN + r")"),
    "准考证打印": re.compile(r"准考证(?:打印|下载)?(?:时间|日期)?[^。；]{0,18}?(" + _DATE + r")"),
    "成绩公布": re.compile(r"成绩(?:公布|查询|发布)(?:时间|日期)?[^。；]{0,18}?(" + _DATE + r")"),
    "公示时间": re.compile(r"公示期?[^。；]{0,18}?(" + _NUM + r")"),
    "年龄": re.compile(r"(\d{2}\s*周岁(?:以下|以上|及以下|及以上)?)"),
    "学历": re.compile(r"((?:研究生|本科|大专|博士|硕士|大学本科)(?:及以上|以上|学历)?)"),
    "学位": re.compile(r"((?:学士|硕士|博士)(?:及以上|以上)?学位?)"),
    "专业要求": re.compile(r"专业(?:要求)?[：:为]\s*([^。；\n]{2,20})"),
    "政治面貌": re.compile(r"政治面貌[^。；]{0,8}?((?:中共党员|党员|共青团员|不限)[^。；]{0,8})"),
    "工作经历": re.compile(r"(\d+\s*年(?:以上)?(?:基层)?工作经历)"),
    "基层年限": re.compile(r"基层[^。；]{0,10}?(\d+\s*年(?:以上)?)"),
    "服务年限": re.compile(r"(?:最低服务年限|服务年限|最低服务期限)[^。；]{0,12}?(\d+\s*年)"),
    "费用": re.compile(r"(?:考务费|考试费|报名费|笔试费)[^。；]{0,16}?(" + _NUM + r")"),
    "合格分数线": re.compile(r"合格分数线[^。；]{0,20}?(" + _NUM + r")"),
    "面试比例": re.compile(r"(?:面试|考察)(?:人选)?[^。；]{0,12}?(\d+\s*[:：]\s*\d+)"),
    "笔试科目": re.compile(r"笔试科目[：:]\s*([^。；\n]{2,20})"),
    "成绩计算": re.compile(r"((?:总成绩|综合成绩)[^。；]{0,30}?[=＝][^。；\n]{2,30})"),
    "户籍": re.compile(r"(?:本市|本省|当地)?户籍(?:要求)?[^。；]{0,12}?(不限|限[^。；]{0,12})"),
    "报名方式": re.compile(r"报名(?:方式|渠道)[^。；]{0,6}?([^。；\n]{2,20})"),
    "报名网站": re.compile(r"(https?://[^\s，。；）)]+)"),
    "缴费时间": re.compile(r"缴费(?:时间|日期)?[^。；]{0,18}?(" + _SPAN + r")"),
    "体检时间": re.compile(r"体检(?:时间|日期)?[^。；]{0,18}?(" + _SPAN + r")"),
    "咨询电话": re.compile(r"(?:咨询|联系)电话[^。；]{0,6}?([\d\-—\s]{7,20})"),
}


def extract_fields(text: str) -> dict[str, dict]:
    """返回 {字段名: {"value": 原文片段, "start": 起始下标}}；抽不到就不出现。"""
    if not text:
        return {}
    out: dict[str, dict] = {}
    for name, pattern in _PATTERNS.items():
        match = pattern.search(text)
        if not match:
            continue
        value = (match.group(1) or "").strip()
        if not value:
            continue
        out[name] = {"value": value, "start": match.start(1)}
    return out


def field_names(text: str) -> set[str]:
    return set(extract_fields(text))


__all__ = ["extract_fields", "field_names", "_PATTERNS"]
