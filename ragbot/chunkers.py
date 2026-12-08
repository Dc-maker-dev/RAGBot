"""Local, deterministic chunkers. Offsets are half-open Python character indexes.

All non-tabular chunks are exact source slices. Row chunks repeat the header;
their start/end address only the original data record (also in meta['row_text']).
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field


@dataclass
class Chunk:
    text: str
    start: int
    end: int
    meta: dict = field(default_factory=dict)


_CN = '一二三四五六七八九十百千万零〇两'
_HEADINGS = (
    (0, re.compile(rf'^第[{_CN}\d]+[章篇部]')),
    (1, re.compile(rf'^[{_CN}]+[、．.]')),
    (2, re.compile(rf'^[（(][{_CN}]+[）)]')),
    (3, re.compile(r'^\d+(?:\.\d+)+\s*\S|^\d+[、．.]\s*\S')),
    (4, re.compile(r'^[①②③④⑤⑥⑦⑧⑨⑩]')),
    # Markdown 标题（2026-11-24）：迁移实验里 .md 材料 44 块的章节信息全丢，
    # 因为原来只认中文编号。`#` 的个数决定层级，`#` 后面必须有空白才算标题。
    (0, re.compile(r'^#[ 	]+[^ 	]')),
    (1, re.compile(r'^##[ 	]+[^ 	]')),
    (2, re.compile(r'^###[ 	]+[^ 	]')),
    (3, re.compile(r'^####[ 	]+[^ 	]')),
    (4, re.compile(r'^#####[ 	]+[^ 	]')),
    (5, re.compile(r'^######[ 	]+[^ 	]')),
)


def _integer(value, name, minimum):
    if type(value) is not int or value < minimum:
        raise ValueError(f'{name} must be an integer >= {minimum}')


def _lines(text):
    offset = 0
    for raw in text.splitlines(keepends=True):
        content = raw.rstrip('\r\n')
        yield offset, offset + len(content), content
        offset += len(raw)


def _paragraphs(text):
    if not text.strip():
        return []
    separators = list(re.finditer(r'(?:\r?\n)[ \t]*(?:\r?\n)+', text))
    boundaries = [0] + [m.end() for m in separators] + [len(text)]
    if not separators:
        candidates = [(a, b) for a, b, _ in _lines(text)]
    else:
        candidates = list(zip(boundaries, boundaries[1:]))
    spans = []
    for a, b in candidates:
        while a < b and text[a].isspace():
            a += 1
        while b > a and text[b-1].isspace():
            b -= 1
        if a < b:
            spans.append((a, b))
    return spans


def paragraph_pack(text: str, target_chars=700, overlap_paras=1) -> list[Chunk]:
    _integer(target_chars, 'target_chars', 1)
    _integer(overlap_paras, 'overlap_paras', 0)
    spans = _paragraphs(text)
    out, start = [], 0
    while start < len(spans):
        end, size = start, 0
        while end < len(spans) and size < target_chars:
            a, b = spans[end]
            size += b-a
            end += 1
        a, b = spans[start][0], spans[end-1][1]
        out.append(Chunk(text[a:b], a, b, {'para_start': start+1, 'para_end': end}))
        if end == len(spans):
            break
        start = max(start+1, end-overlap_paras)
    return out


def _sentence_spans(text, start, end):
    position = start
    for match in re.finditer(r'[。！？!?；;](?:[”’」』]*)|(?<=[a-zA-Z0-9])\.(?=\s|$)', text[start:end]):
        stop = start + match.end()
        if stop > position:
            yield position, stop
            position = stop
    if position < end:
        yield position, end


def heading_tree(text: str, max_chars=700, overlap=1) -> list[Chunk]:
    """Merge neighboring short sections; overlap is number of previous sentences.

    max_chars is a soft packing target, never a reason to cut a sentence. Merged
    chunks retain every heading path with its source offset, not a made-up prefix.
    """
    _integer(max_chars, 'max_chars', 1)
    _integer(overlap, 'overlap', 0)
    if not text.strip():
        return []
    headings, stack = [], {}
    for a, b, line in _lines(text):
        stripped = line.strip()
        for level, pattern in _HEADINGS:
            if pattern.match(stripped):
                # Long numbered clauses remain body, but their hierarchy marker is tracked.
                title = re.sub(r'^#+[ 	]*', '', stripped)
                title = re.split(r'[。；]', title, maxsplit=1)[0][:80]
                # 纯数字/编号（如 "2.1.5)."、参考文献里的 DOI）不是章节标题，
                # 否则论文的参考文献会被拆成一层层假小节（2026-12-08）。
                if not re.search(r'[A-Za-z一-鿿]', title):
                    continue
                stack = {k:v for k,v in stack.items() if k < level}
                stack[level] = title
                headings.append({'start': a, 'title': title, 'level': level,
                                 'path': [stack[k] for k in sorted(stack)]})
                break
    cuts = sorted({0, len(text), *(h['start'] for h in headings)})
    units = []
    for a, b in zip(cuts, cuts[1:]):
        if b-a > max_chars*1.5:
            units.extend(_sentence_spans(text, a, b))
        else:
            units.append((a, b))
    packed = []
    start, end = units[0]
    chapter_starts = {h['start'] for h in headings if h['level'] == 0}
    for a, b in units[1:]:
        if a not in chapter_starts and ((end-start < max_chars and b-start <= max_chars*1.5)
                                        or (b-a < max_chars*.4 and b-start <= max_chars*1.5)):
            end = b
        else:
            packed.append((start, end))
            start, end = a, b
    packed.append((start, end))
    out = []
    for index, (a, b) in enumerate(packed):
        source_start = a
        if index and overlap and a not in chapter_starts:
            previous_start = packed[index-1][0]
            sentences = list(_sentence_spans(text, previous_start, a))
            if sentences:
                source_start = sentences[max(0, len(sentences)-overlap)][0]
        current = [h for h in headings if source_start <= h['start'] < b]
        parent = next((h['path'] for h in reversed(headings) if h['start'] <= a), [])
        out.append(Chunk(text[source_start:b], source_start, b,
                         {'heading_path': parent, 'headings': current, 'core_start': a}))
    return out


def clause(text: str) -> list[Chunk]:
    markers = []
    chapter = section = ''
    for a, b, line in _lines(text):
        value = line.strip()
        if re.match(rf'^第[{_CN}\d]+章', value):
            chapter, section = value, ''
            markers.append(('heading', a, None))
        elif re.match(rf'^第[{_CN}\d]+节', value):
            section = value
            markers.append(('heading', a, None))
        elif match := re.match(rf'^(第[{_CN}\d]+条)', value):
            markers.append(('clause', a, {'clause_no': match.group(1),
                                        'heading_path': [v for v in (chapter,section) if v]}))
    # 紧贴在条文前面的章/节标题属于这一条的开头。若把标题留给上一条，标题到下一个
    # 行首条文之间的正文（例如“第九章诉讼时效”后面那一整条）就没有归属，会被整段丢掉。
    bound = []
    for index, (kind, a, meta) in enumerate(markers):
        if kind != 'clause':
            continue
        head = index
        while head > 0 and markers[head-1][0] == 'heading':
            head -= 1
        bound.append((meta, markers[head][1]))
    if bound and bound[0][1] > 0:
        # 第一条之前的文首（使用说明、当事人信息、定义条款）也不能丢。
        bound[0] = (bound[0][0], 0)
    out = []
    for n, (meta, a) in enumerate(bound):
        b = bound[n+1][1] if n+1 < len(bound) else len(text)
        out.append(Chunk(text[a:b], a, b, meta))
    return out


def row(text: str, table_name='') -> list[Chunk]:
    """CSV/TSV only. Parse quoted delimiters, CRLF and multiline fields faithfully."""
    if not isinstance(table_name, str):
        raise ValueError('table_name must be text')
    lines = list(_lines(text))
    if not lines:
        return []
    # Explicit delimiter candidates avoid csv.Sniffer guessing prose punctuation.
    for delimiter in ('\t', ','):
        reader = csv.reader(io.StringIO(text, newline=''), delimiter=delimiter, strict=True)
        records, consumed = [], 0
        try:
            for fields in reader:
                stop = reader.line_num
                if fields:
                    a = lines[consumed][0]
                    b = lines[stop-1][1]
                    records.append((fields,a,b))
                consumed = stop
        except csv.Error:
            continue
        if len(records) < 2:
            continue
        header, ha, hb = records[0]
        header = [v.lstrip('\ufeff').strip() for v in header]
        if len(header) < 2 or len(set(header)) != len(header) or not all(header):
            continue
        if any(len(fields) != len(header) for fields,_,_ in records[1:]):
            continue
        if any(len(v) > 80 for v in header):
            continue
        return [Chunk(text[ha:hb]+'\n'+text[a:b],a,b,
                      {'table_name': table_name, 'fields': header, 'values': fields,
                       'row_index':i, 'row_text':text[a:b], 'header_start':ha,
                       'header_end':hb, 'delimiter':delimiter})
                for i,(fields,a,b) in enumerate(records[1:],1)]
    return []

def fingerprint() -> str:
    """切片算法的指纹：算法一改就变，用来判断"库是不是上一版切片建的"。

    语料没变但切片规则变了时，corpus_sha256 是查不出来的——这个能查出来。
    """
    import hashlib
    import inspect

    digest = hashlib.sha256()
    for name in ("paragraph_pack", "heading_tree", "clause", "row"):
        digest.update(inspect.getsource(globals()[name]).encode("utf-8"))
    return digest.hexdigest()[:16]
