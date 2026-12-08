# -*- coding: utf-8 -*-
"""题面 → 字段解析（确定性规则，不调模型）。

解决一个贯穿全项目的问题：A3 的限源清单、判据 v2 的事实单元、拒答三态的
"问的字段在不在证据里"，都要先知道**题面到底在问哪个字段**。
以前这份信息靠人工给，新题集没有，所以全都泛化不了；这里把它自动化。

输出：
  field       date / duration / score / ratio / count / recruits / set / unknown
  doc_class   该看哪类文件（None 表示不限）
"""
from __future__ import annotations

import re

_FIELD_RULES = (
    ('duration', ('时限', '多长时间', '多少分钟', '时长', '考试时间', '年限', '服务期', '服役年限', '几日内', '多久')),
    ('decimal', ('几位小数', '保留几', '进位', '尾数', '小数点后')),
    ('score', ('满分', '多少分', '合格线', '分数线', '分值', '总分', '像素')),
    ('ratio', ('比例', '权重', '占比', '百分比', '开考比例', '占多少')),
    ('recruits', ('多少人', '多少名', '招录多少', '计划招录', '人数', '总人数')),
    # 日期要排在 set 前面：否则「哪一天」会被 '哪一' 抢走
    ('date', ('日期', '哪天', '哪一天', '何日', '几月几日', '截止日', '报到时间',
              '起止时间', '何时', '年月', '月份', '开始', '起止')),
    ('set', ('包括哪几', '分为哪几', '哪几种', '哪两类', '哪两档', '有哪些', '哪几个',
             '哪份', '哪门', '哪两种', '哪些', '哪类', '哪个考区', '哪个网站')),
    ('policy', ('如何规定', '怎样', '什么要求', '如何处理', '如何合成', '如何计算',
                '规定是什么', '原话', '如何', '什么条件', '什么', '几次', '是否', '能否')),
)
_DOC_RULES = (
    ('大纲', ('大纲', '考试大纲', '科目', '行测', '申论', '专业科目')),
    ('报考指南', ('报考指南', '诚信报考', '报名流程')),
    ('考务问答', ('考务', '缴费', '准考证', '报名费', '考试费')),
)


def parse_field(question: str) -> dict:
    q = str(question or '')
    field = 'unknown'
    for name, words in _FIELD_RULES:
        if any(w in q for w in words):
            field = name
            break
    doc = None
    for name, words in _DOC_RULES:
        if any(w in q for w in words):
            doc = name
            break
    return {'field': field, 'doc_class': doc}


def needs_verbatim(question: str) -> bool:
    """「原文怎样表述」这类题要求逐字，可用于判据选择。"""
    return bool(re.search(r'原文(怎样|如何)?表述|原文是|原文怎么', str(question or '')))
