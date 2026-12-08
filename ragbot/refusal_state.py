# -*- coding: utf-8 -*-
"""拒答三态：有据 / 部分有据 / 无据（**诊断用，不参与拒答决策**）。

设计出处：汇报材料/1105/阶段文档/1102_拒答三态设计与检索覆盖.md
实测裁定：汇报材料/1105/阶段文档/1103_拒答三态_实现与测量.md

为什么只做诊断、不接拒答：
  在 1,107 行冻结答案上，"答案里的值在上下文里找不到"会命中 9 道**模型本来答对**的题
  （多值是答题的正常写法，如同时引用两个日期），据此拒答会直接掉分；
  而它一道 must_refuse 都没抓出来（42 道全被判"有据"）。所以它只做标注，不改行为。

判据（运行时可算，不需要金标）：
  · 上下文为空 → 无据
  · 答案取值（日期/带单位的数）全部能在上下文里找到 → 有据
  · 否则 → 部分有据，并给出缺失的值
"""
from __future__ import annotations

import re

STATES = ('有据', '部分有据', '无据')

_VALUE = re.compile(
    r'\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日'
    r'|\d{1,2}\s*月\s*\d{1,2}\s*日'
    r'|\d{4}\s*年'
    r'|\d+(?:\.\d+)?\s*(?:元|万元|名|人|个|次|分钟|小时|天|日|周岁|岁|%|科|门|类|倍)'
)
_CITE = re.compile(r'【(?:出处|来源)[^】]*】')


def _norm(text: str) -> str:
    return re.sub(r'\s+', '', str(text or ''))


def values(text: str) -> list[str]:
    """答案里可核对的值（去出处标记后）。"""
    return [_norm(m.group(0)) for m in _VALUE.finditer(_CITE.sub('', text or ''))]


def classify(answer: str, context: str) -> dict:
    """返回 {'state': 有据|部分有据|无据, 'missing': [...], 'checked': n}。

    纯函数、无副作用；调用方自行决定怎么用（当前只写进记录，不触发拒答）。
    """
    if not _norm(context):
        return {'state': '无据', 'missing': [], 'checked': 0, 'reason': '上下文为空'}
    body = _CITE.sub('', answer or '')
    vs = [_norm(m.group(0)) for m in _VALUE.finditer(body)]
    ctx = _norm(context)
    missing = [v for v in vs if v not in ctx]
    return {'state': '有据' if not missing else '部分有据',
            'missing': missing, 'checked': len(vs),
            'reason': '取到的值均可在上下文定位' if not missing else '有值在上下文找不到'}
