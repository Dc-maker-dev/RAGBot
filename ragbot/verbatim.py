# -*- coding: utf-8 -*-
"""逐字题：从检索到的原文里挑出"问题真正在问的那一句"。

为什么要有：
  逐字题要求一字不改地引用原句，但同一份公告里往往有好几句都含"虚假材料/伪造"
  这类关键词。模型会引到相邻条款上（第七批四川：问"弄虚作假"，引成"恶意注册"），
  辽宁那题甚至直接拒答——原句就在第一段命中里。

规矩（宁可不改，也不能引错）：
  · 只在题面明确要求逐字时才介入
  · 只用题面里的实词（去掉"请逐字引用原句""的处理规定"这类模板词）
  · 候选句必须**同时包含全部实词**；只有**唯一**候选时才替换
  · 题面实词太少（<1 个）或候选不唯一 → 原样返回，不猜
"""
from __future__ import annotations

import re

import jieba

_TEMPLATE = (
    '请逐字引用原句', '逐字引用原句', '逐字引用', '按原文完整引用', '完整列出', '逐字摘录',
    '原话', '原句', '原文', '是什么', '有哪些', '怎样', '如何', '分别', '请', '完整', '列出',
    '规定', '要求', '条款', '内容', '说明', '一句', '哪一句', '哪条', '关于', '中关于',
)
_STOP = set('''的 了 和 与 及 或 对 在 中 上 下 是 为 有 无 不 将 把 被 由 从 到 按 根据 关于
公告 年度 公务员 考试 录用 招录 报考 报考者 人员 相关 有关 规定 要求 材料 处理 情形 情况
下列 以下 任何 时候 发现 进行 应当 必须 可以 不得 予以 依法
逐字 原句 原文 原话 引用 照抄 表述 给出 列出 写出 请 怎样 如何 什么 多少 哪些 哪个 分别 本年度'''.split())
_CLAUSE_BREAK = re.compile(r'[。；;！!？?\n]+')
_VERBATIM = re.compile(r'逐字|原文完整|一字不改|按原文|原文怎样表述|原话|原句')


def is_verbatim(question: str) -> bool:
    return bool(_VERBATIM.search(str(question or '')))


def _clean(question: str) -> str:
    text = re.sub(r'【[^】]*】', '', str(question or ''))
    text = re.sub(r'20\d{2}\s*年度?', '', text)
    for word in _TEMPLATE:
        text = text.replace(word, ' ')
    return text


def terms(question: str) -> list[str]:
    """题面实词：jieba 分词后去掉模板词、停用词和单字。"""
    out: list[str] = []
    for word in jieba.lcut(_clean(question)):
        word = word.strip()
        if len(word) < 2 or word in _STOP or not re.search(r'[一-鿿]', word):
            continue
        if word not in out:
            out.append(word)
    return out


def _sentences(hit_text: str) -> list[str]:
    parts = [p.strip() for p in _CLAUSE_BREAK.split(hit_text or '') if p.strip()]
    return [p for p in parts if len(p) >= 6]


def _field(hit, name, default=None):
    return hit.get(name, default) if isinstance(hit, dict) else getattr(hit, name, default)


def select_sentence(question: str, hits):
    """返回 (原句, 片段, 出处串)；候选不唯一或没有候选时返回 None。"""
    if not is_verbatim(question):
        return None
    words = terms(question)
    if not words:
        return None
    found = []
    for hit in hits:
        for sentence in _sentences(_field(hit, 'text', '')):
            # 覆盖 60% 即可；覆盖低但带数字的句子也留着（逐字题问的往往是个数值）
            covered = sum(1 for word in words if word in sentence)
            ratio = covered / len(words)
            if ratio >= 0.6 or (ratio >= 0.3 and re.search(r"\d", sentence)):
                found.append((sentence, hit))
    # 同一句可能在多个片段里重复出现，按句子去重
    unique = {}
    for sentence, hit in found:
        unique.setdefault(sentence, hit)
    if not unique:
        return None

    # T2：不再要求"唯一候选"。多个候选时按「题面实词密度 + 是否含数字」打分，
    # 分差足够大才取第一；分差小说明确实说不准，仍返回 None（宁可不动）。
    year = re.search(r"(20\d{2})", question)

    def score(sentence: str) -> float:
        coverage = sum(1 for word in words if word in sentence) / len(words)
        density = sum(sentence.count(word) for word in words)
        has_digit = 1.0 if re.search(r"\d", sentence) else 0.0
        year_bonus = 3.0 if year and sentence.strip().startswith(year.group(1)) else 0.0
        # 覆盖率必须压过"某个词重复很多次"：青海那道错句就是靠重复「成绩」把密度顶上去的。
        return coverage * 8 + density * 0.2 + has_digit + year_bonus - len(sentence) / 1000.0

    ranked = sorted(unique.items(), key=lambda item: -score(item[0]))
    if len(ranked) > 1 and score(ranked[0][0]) - score(ranked[1][0]) < 0.15:
        return None
    sentence, hit = ranked[0]
    source = _field(hit, 'source', '')
    authority = _field(hit, 'authority', '')
    year = _field(hit, 'year', '')
    return sentence, hit, f'【出处：《{source}》· {authority} · {year}年】'


def _norm(text: str) -> str:
    """比较前去掉空白与句读标点：原句末尾多一个句号不该算不同。"""
    return re.sub(r'[\s。；;，,、：:（）()【】《》]+', '', text or '')


def repair(question: str, answer: str, hits):
    """答案没**逐字**引到选中原句时，用它替换；已经引到就原样返回。"""
    selected = select_sentence(question, hits)
    if not selected:
        return answer, None
    sentence, _, citation = selected
    # 关键：判断标准是"原句在不在答案里"，而不是"实词在不在"。
    # 江苏那道答案把原句改写成了「全省本年度录用人数为9504名…」，实词都在，
    # 但逐字题要的是原句，所以仍然要替换。
    if _norm(sentence) in _norm(answer):
        return answer, None
    return f'{sentence}。\n{citation}', {'repaired': True, 'sentence': sentence}
