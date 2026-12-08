# -*- coding: utf-8 -*-
"""版本对照题：双版并列检索 + 按年度自检（零依赖，便于单测）。

【为什么单独一条路】
  问「2025版与2026版分别怎么规定」时，现行做法是一次 `year_min=2025` 检索取
  top-k：两个年度在同一个池子里抢名额，某一版的关键段落可能整段落选。
  2026-11-09 第六批 48 道版本题里，20 道错题有 17 道属于这种「原文没进上下文」。

【两条确定性规则】
  ① 识别：年份必须紧贴「版」或「年度」，才算题目问到的版本。
     顺口提到的年份（"2020年离岗例子"）不触发，避免把普通题改坏。
  ② 自检：答案里某个年度的句子，取到的值必须能在**该年度**资料里找到；
     找到另一年度里 → 串年；两版都找不到 → 无出处；整年没提 → 未作答。
     自检只在生成之后跑，发现问题就带着具体缺口重答一次，改的是答案本身。
"""
from __future__ import annotations

import re

# 年份后面紧跟「版」或「年度」才算版本；允许中间有空白。
_VERSION_YEAR = re.compile(r'(20\d{2})\s*(?:年度)?\s*版|(20\d{2})\s*年度')

# 与 ragbot/refusal_state.py 同一套取值口径：日期、带单位的数。
_VALUE = re.compile(
    r'\d{4}\s*年\s*\d{1,2}\s*月\s*\d{1,2}\s*日'
    r'|\d{1,2}\s*月\s*\d{1,2}\s*日'
    r'|\d{4}\s*年'
    r'|\d+(?:\.\d+)?\s*(?:元|万元|名|人|个|次|分钟|小时|天|日|周岁|岁|%|科|门|类|倍)'
)
_CITE = re.compile(r'【(?:出处|来源)[^】]*】')
_YEAR = re.compile(r'20\d{2}')
_CLAUSE = re.compile(r'[^。；;\n]+')
_SUBCLAUSE = re.compile(r'[^，,、]+')


def _norm(text: str) -> str:
    return re.sub(r'\s+', '', str(text or ''))


def version_years(question: str) -> tuple[int, ...]:
    """题目里被当作版本问到的年份（按出现顺序去重）。"""
    years: list[int] = []
    for match in _VERSION_YEAR.finditer(question or ''):
        year = int(match.group(1) or match.group(2))
        if year not in years:
            years.append(year)
    return tuple(years)


def is_version_question(question: str) -> bool:
    return len(version_years(question)) >= 2


def merge_interleaved(groups, limit: int | None = None) -> list:
    """按轮次交错合并多组检索结果：A1,B1,A2,B2…，去重并重排名次。

    交错而不是拼接，是为了让两个版本的片段都落在上下文前排——
    长上下文里，排在后半段的资料更容易被模型忽略。
    """
    merged, seen = [], set()
    for index in range(max((len(group) for group in groups), default=0)):
        for group in groups:
            if index >= len(group):
                continue
            hit = group[index]
            key = _field(hit, 'id') or _field(hit, 'text')
            if key in seen:
                continue
            seen.add(key)
            merged.append(hit)
            if limit is not None and len(merged) >= limit:
                break
        if limit is not None and len(merged) >= limit:
            break
    for rank, hit in enumerate(merged, 1):
        if isinstance(hit, dict):
            hit['rank'] = rank
        else:
            hit.rank = rank
    return merged


def _values(text: str) -> list[str]:
    return [_norm(match.group(0)) for match in _VALUE.finditer(_CITE.sub('', text or ''))]


def _value_in(value: str, context: str) -> bool:
    """值是否能在该年度资料里找到。

    日期允许去掉年份再比：资料写「3月15日」、答案写「2025年3月15日」是同一件事，
    年度已经由片段标签和分年上下文确定。不这样做会把正确答案误判成无出处
    （2026-11-20 实测：湖北 3 遍都因此被自检改成「未提及」）。
    """
    if value in context:
        return True
    match = re.fullmatch(r'20\d{2}年(\d{1,2}月\d{1,2}日)', value)
    return bool(match) and match.group(1) in context


def grounded_values(answer: str, hits) -> set[str]:
    """答案里能在检索到的资料中找到出处的值。"""
    context = _norm(''.join(_field(hit, 'text', '') for hit in hits))
    return {value for value in _values(answer) if _value_in(value, context)}


def lost_grounded(first: str, second: str, hits) -> list[str]:
    """重答把第一版里有出处的值删掉了——宁可保留第一版，也不让自检把对的改没。"""
    kept = {value for value in _values(second) if _value_in(value, _norm(''.join(
        _field(hit, 'text', '') for hit in hits)))}
    return sorted(grounded_values(first, hits) - kept)


def _sentence_gaps(sentence: str, year: int, own: str, other: str) -> list[dict]:
    gaps = []
    for match in _VALUE.finditer(sentence):
        value = _norm(match.group(0))
        if _value_in(value, own):
            continue
        kind = '串年' if _value_in(value, other) else '无出处'
        gaps.append({'year': year, 'kind': kind, 'facts': [value]})
    return gaps


def _field(hit, name, default=None):
    """兼容 Hit 对象与 asdict 后的 dict（评测记录里是 dict）。"""
    if isinstance(hit, dict):
        return hit.get(name, default)
    return getattr(hit, name, default)


def version_gaps(answer: str, hits, years) -> list[dict]:
    """按年度核对答案；空列表表示没有发现缺口。

    句子同时提到两个年度时，先按逗号切成小句再归年；
    切不开（一个小句里两个年度都在）就跳过——宁可漏报，不误报。
    """
    years = tuple(years)
    body = _CITE.sub('', answer or '')
    contexts = {year: '' for year in years}
    others = {year: '' for year in years}
    for hit in hits:
        for year in years:
            (contexts if _field(hit, 'year') == year else others)[year] += _field(hit, 'text', '')
    contexts = {year: _norm(text) for year, text in contexts.items()}
    others = {year: _norm(text) for year, text in others.items()}

    addressed = {year: False for year in years}
    gaps: list[dict] = []
    # 答案里只要用了「YYYY版/YYYY年度」标记，就只认标记，不认裸年份：
    # 日期里的年份（"2025年11月4日"）不是版本标签，否则 2026 版段落会被判成 2025 版。
    marked = any(re.search(rf'{year}\s*(?:年)?\s*(?:版|年度)', body) for year in years)
    for sentence in _CLAUSE.findall(body):
        if marked:
            mentioned = [year for year in years
                         if re.search(rf'{year}\s*(?:年)?\s*(?:版|年度)', sentence)]
        else:
            mentioned = [year for year in years if str(year) in sentence]
        if not mentioned:
            continue
        units = [sentence] if len(mentioned) == 1 else _SUBCLAUSE.findall(sentence)
        for unit in units:
            unit_years = [year for year in years if str(year) in unit]
            if len(unit_years) >= 2:
                # 一句话同时讲两年（"2025版和2026版均为…"）：算作两个年度都答了，
                # 但不做逐年取值归属——切不开就不猜。
                for year in unit_years:
                    addressed[year] = True
                continue
            if not unit_years:
                continue
            year = unit_years[0]
            addressed[year] = True
            gaps.extend(_sentence_gaps(unit, year, contexts[year], others[year]))
    for year in years:
        if not addressed[year]:
            gaps.append({'year': year, 'kind': '未作答', 'facts': []})

    deduped, seen = [], set()
    for gap in gaps:
        key = (gap['year'], gap['kind'], tuple(gap['facts']))
        if key not in seen:
            seen.add(key)
            deduped.append(gap)
    return deduped


def evidence_hints(question: str, hits, years, limit: int = 2) -> list[str]:
    """给缺口年度找"资料里读得到的那几句"，帮模型改对，而不是只告诉它错了。

    只挑同时含题面实词和数字/日期的句子；挑不到就返回空，不硬凑。
    """
    try:
        from .verbatim import terms as _terms
    except Exception:
        return []
    words = _terms(question or '')
    out: list[str] = []
    for year in years:
        picked = 0
        for hit in hits:
            if int(_field(hit, 'year') or 0) != int(year):
                continue
            for sentence in re.split('[。；;\\n]+', _field(hit, 'text', '') or ''):
                sentence = sentence.strip()
                if len(sentence) < 8 or len(sentence) > 80:
                    continue
                if not re.search(r'\d', sentence):
                    continue
                if words and not any(word in sentence for word in words):
                    continue
                if sentence in out:
                    continue
                out.append(f'  · {year}版资料：「{sentence}」')
                picked += 1
                if picked >= limit:
                    break
            if picked >= limit:
                break
    return out


def correction_message(gaps, question=None, hits=None) -> str:
    """把自检缺口变成给模型的重答指令；只描述缺口，不泄露金标。"""
    lines = ['你上一版回答在「版本对照」上有问题，请重写：']
    for gap in gaps:
        year, kind = gap['year'], gap['kind']
        facts = '、'.join(f'「{fact}」' for fact in gap['facts'])
        if kind == '未作答':
            lines.append(f'- {year}版没有任何结论——必须单独作答。')
        elif kind == '串年':
            lines.append(f'- {year}版用了另一年度的值{facts}，{year}版资料里没有它。')
        else:
            lines.append(f'- {year}版的{facts}在资料里找不到出处。')
    if question and hits:
        hint_lines = evidence_hints(question, hits, [gap['year'] for gap in gaps])
        if hint_lines:
            lines.append('该年度资料里能读到的相关原句（只引用、不要改写）：')
            lines.extend(hint_lines)
    lines.append('规则：2025版、2026版各自单独作答；每个年度只引用标注为该年度的资料；'
                 '资料里能读到的内容必须保留，不得因为核对而改成「未提及」；'
                 '只有在**该年度整段资料确实没有相关内容**时才写「该年度资料未提及」，不得用另一年度顶替。')
    return '\n'.join(lines)


VERSION_SYSTEM = """
本题是【版本对照题】：题目同时问了两个年度的规定，上面的第 4 条（以年度最新为准）**不适用**。
额外要求：
A. 必须按年度分别作答：先写「YYYY版：…」，再写「YYYY版：…」，每个年度都要有结论。
B. 每个年度的结论只能引用【参考资料】里标注为该年度的片段；不得拿一个年度的规定代替另一个年度。
C. 某一年度的资料确实没有相关内容时，直接写「YYYY版资料未提及」，不要拿另一年度的内容补。
"""
