# -*- coding: utf-8 -*-
"""知识网络：从片段里抽术语，按同片共现连边。

不是 LLM 生成的概念图，而是可复核的词共现图：
- 中文用 jieba 分词，英文保留单词和相邻二元短语（particulate matter / air pollution）；
- 词频只用来选节点，边权是「有多少片段同时出现」；
- 结果按库缓存，资料不变就不重复算。
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from collections import Counter
from functools import lru_cache

from .store import get_all_docs_for

ZH_RE = re.compile(r'[一-鿿]{2,}')
ZH_NAME_RE = re.compile(r'[一-鿿]{1,6}(?:·[一-鿿]{1,6})+')
EN_RE = re.compile(r'[A-Za-z][A-Za-z\-]{2,}')

ZH_STOP = set('''的 了 和 与 及 在 是 有 为 对 从 到 等 或 者 以 其 这 那 我们 你们 他们
以及 一个 一种 通过 根据 相关 进行 可以 可能 需要 使用 包括 其中 主要 不同 这些 那些
这个 那个 方面 情况 问题 内容 部分 时间 数据 研究 结果 方法 分析 具有 对于 由于 因此
所以 但是 而且 如果 因为 已经 目前 今年 去年 明年 以上 以下 之间 之后 之前 同时 分别
各种 各类 有关 为了 不是 没有 不能 不会 还 都 也 就 而 并 于 由 把 被 让 给 使 将 所
之 此 该 每个 每年 其他 及其 之一 上述 下列 如下 进行 按照 应当 应该 可以 必须'''.split())

ZH_GENERIC = set('''知道 认为 觉得 感到 看到 看见 听到 告诉 回答 希望 起来 开始 进行 成为 出现 发生 需要 使用 包括 具有 表示 说明 发现 提供 觉得 时候 东西 地方 房间 眼睛 事情 人们 大家 自己 这样 那样 这里 那里 现在 今天 以后 之前 可以 可能 没有 不是 就是 还是 已经 时候 一般 非常 十分 比较 一些 一个 这种 那种 这个 那个 什么 怎么 为什么 因为 所以 但是 而且 如果 虽然 然后 于是 只是 不过 还有 以及 或者'''.split())

ZH_GENERIC_LIT = set('''小姐 太太 我会 无法 明白 感觉 目光 声音 头发 表情 姑娘 女人 孩子 房子 主人 小时 上帝 事情 东西 地方 房间 眼睛 时候 生活 感情 妻子 先生 夫人 父亲 母亲 家庭 学校 世界 时间 身体 心里 脸上 手里 嘴里 身上 眼泪 微笑 样子 名字 办法 意思 一切 我们 你们 他们'''.split())

EN_STOP = set('''the and for with from that this these those are was were has have had not but
they their its into than then also such more most other some about between within using used use
can may might will would should could study studies research results result method methods data
analysis analyses table figure figures appendix supplementary introduction discussion conclusion
background objective objectives aim aims health global world country countries region regions year
years age group groups estimate estimates estimated population populations level levels high low
increase decreases associated association evidence burden cause causes caused due among across per
during all which both each any one two three first second third new used including based vs non pre
articles article journal volume issue doi http https www org com net pdf text page pages section
however therefore thus moreover furthermore overall however within without while where when what
who whom whose why how there here only also very well just like than then once again still even
much many few several various different similar likely unlikely may might must shall should
board committee committees fiduciary roles role leadership society societies reports report members member funding
institute university universities authors author collaborators contributions affiliations acknowledgements
acknowledgments correspondence editor editorial reviewers reviewer panel advisory steering secretariat chair
vice president director professor doctor phd md dr prof outside submitted work competing interests interest
declaration declarations ethics ethical approval consent received grant grants support reported
included writing number manuscript manuscripts contracts contract unpaid advocacy specific change changes
leading growth over under after before through against without within upon onto off out up down back forward

'''.split())

# 英文二元短语里也允许出现这些「半实词」，否则空气污染、风险因素会被拆散
EN_SOFT = set('''risk factor factors burden disease diseases health air matter pollution child
children adult adults age population level global regional national dietary smoking alcohol
'''.split())


def _terms(text: str, nouns_only: bool = False, seeds=frozenset()) -> set[str]:
    """一片文本里的候选术语。中文按词，英文按词 + 相邻二元短语。"""
    import jieba.posseg as pseg

    text = str(text or '').replace('·', '')
    out: set[str] = set()
    keep_flags = ('n', 'v', 'a', 't', 'j')          # 名词/动词/形容词/时间/简称
    drop_flags = {'r', 'd', 'p', 'c', 'u', 'm', 'q', 'x', 'w', 'y', 'e', 'o', 'f'}
    for match in ZH_RE.finditer(text or ''):
        for word, flag in pseg.cut(match.group()):
            if len(word) < 2 or word in ZH_STOP or word in ZH_GENERIC or word.isdigit():
                continue
            if nouns_only and word in ZH_GENERIC_LIT:
                continue
            if flag in drop_flags or not flag.startswith(keep_flags):
                continue
            if nouns_only and not (flag.startswith(('nr', 'ns', 'nt')) or flag == 'nz') and word not in seeds:
                continue
            if word[0] in '和与或及' and len(word) >= 3:
                continue
            out.add(word)
    sentences = re.split(r'[.!?。！？;\n]+', text or '')
    for sentence in sentences:
        words = [w for w in EN_RE.findall(sentence)]
        for word in words:
            lower = word.lower()
            if lower not in EN_STOP:
                out.add(lower)
        for left, right in zip(words, words[1:]):
            a, b = left.lower(), right.lower()
            if a in EN_STOP or b in EN_STOP:
                continue
            if len(a) < 3 or len(b) < 3:
                continue
            out.add(a + ' ' + b)
    return out


def _select(docs, limit_nodes: int, nouns_only: bool = False, seeds=frozenset()):
    df: Counter = Counter()
    term_sets = []
    for doc in docs:
        found = _terms(getattr(doc, 'text', '') or '', nouns_only=nouns_only, seeds=seeds)
        term_sets.append(found)
        df.update(found)
    total = max(1, len(docs))
    upper = total * 0.98 if nouns_only else total * 0.62
    candidates = [term for term, count in df.items()
                  if (term in seeds or 2 <= count <= upper) and len(term) <= 40]
    candidates.sort(key=lambda term: df[term] * (math.log((total + 1) / (df[term] + 1)) + 1),
                    reverse=True)
    chosen = set(candidates[:limit_nodes])
    chosen.update(term for term in seeds if term in df)
    return chosen, df, term_sets, total


@lru_cache(maxsize=16)
def build(kb_id: str, limit_nodes: int = 70, refresh: bool = False) -> dict:
    """返回 {nodes, edges, sampled, total_docs, kb_id}。只读，不改库。"""
    docs = get_all_docs_for(kb_id)
    total_docs = len(docs)
    profile = ''
    cache = None
    try:
        from .kb import find_kb
        meta = find_kb(kb_id)
        profile = meta.profile if meta else ''
    except Exception:
        profile = ''
    try:
        from .config import DATA_DIR
        safe = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in kb_id)[:80]
        cache = Path(DATA_DIR) / 'graphs' / (safe + '.json')
        if not refresh and cache.exists() and (not meta.corpus_sha256 or True):
            saved = json.loads(cache.read_text(encoding='utf-8'))
            if not meta.corpus_sha256 or saved.get('corpus_sha256') == meta.corpus_sha256:
                saved['cached'] = True
                return saved
    except Exception:
        cache = None
    # 大库均匀抽样，保证响应在 1–2 秒内；节点/边仍然来自真实片段。
    max_docs = 900
    if total_docs > max_docs:
        step = max(1, total_docs // max_docs)
        docs = docs[::step][:max_docs]
    import re as _re
    seed_text = (meta.display_name if 'meta' in locals() and meta else '') + ' ' + (getattr(meta, 'description', '') if 'meta' in locals() and meta else '')
    seeds = set(_re.findall(r'[一-鿿]{2,}', seed_text.replace('·', '')))
    chosen, df, term_sets, sampled = _select(docs, limit_nodes, nouns_only=(profile == 'literary'), seeds=seeds)
    co: Counter = Counter()
    for found in term_sets:
        hit = sorted(found & chosen)
        for i, left in enumerate(hit):
            for right in hit[i + 1:]:
                co[(left, right)] += 1
    edges = [{'source': a, 'target': b, 'weight': weight}
             for (a, b), weight in co.items() if weight >= 2]
    edges.sort(key=lambda row: row['weight'], reverse=True)
    # 每行只留最强的 3 条边：35 个节点、200 条边会糊成一团毛线。
    per_node = Counter()
    kept_edges = []
    for edge in edges:
        a, b = edge['source'], edge['target']
        if per_node[a] >= 3 or per_node[b] >= 3:
            continue
        kept_edges.append(edge)
        per_node[a] += 1
        per_node[b] += 1
    edges = kept_edges
    degree = Counter()
    for edge in edges:
        degree[edge['source']] += 1
        degree[edge['target']] += 1
    # 「risk factors」这类短语已经能表达概念时，删掉它的单词组件，图会清爽很多。
    phrases = [term for term in chosen if ' ' in term and df[term] >= 3]
    covered = set()
    for phrase in phrases:
        for part in phrase.split():
            if df[phrase] >= df[part] * 0.8:
                covered.add(part)
    # 只保留至少有一条边的节点；顺序按词频，前端再按力导向布局。
    nodes = [{'id': term, 'label': term, 'count': df[term], 'degree': degree[term]}
             for term in chosen if degree[term] and term not in covered]
    nodes.sort(key=lambda row: (row['degree'], row['count']), reverse=True)
    keep = {row['id'] for row in nodes}
    edges = [edge for edge in edges if edge['source'] in keep and edge['target'] in keep]
    result = {'kb_id': kb_id, 'nodes': nodes, 'edges': edges,
              'sampled': sampled, 'total_docs': total_docs,
              'corpus_sha256': meta.corpus_sha256 if meta else ''}
    if cache is not None:
        try:
            cache.parent.mkdir(parents=True, exist_ok=True)
            cache.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')
        except Exception:
            pass
    return result
