"""Canonical, read-only document views for current and legacy knowledge stores."""
from pathlib import Path
from functools import lru_cache
import json
import re
import sqlite3

ROOT = Path(__file__).resolve().parents[1]


def _read(path):
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            return path.read_text(encoding=encoding)
        except UnicodeError:
            continue
    return ''


def _raw_source(meta, name, hints):
    candidates = [Path(hint) for hint in hints if hint]
    base = Path(meta.path)
    candidates += [base / 'sources' / name, base.parent / name]
    if getattr(meta, 'kb_id', '') == 'jane_eyre':
        candidates.append(base.parent / '原文_utf8.txt')
    for candidate in candidates:
        if not candidate.is_absolute():
            candidate = ROOT / candidate
        candidate = candidate.resolve()
        if candidate.is_relative_to(ROOT) and candidate.suffix.lower() in ('.txt', '.md', '.csv') and candidate.is_file():
            return candidate
    return None


def _legacy_rows(meta):
    path = Path(meta.path) / 'chroma.sqlite3'
    if not path.is_file():
        return []
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)
    try:
        # Scope to the registered collection; never query embeddings or call a model.
        result = db.execute('''SELECT e.embedding_id, m.key, m.string_value, m.int_value
            FROM embeddings e JOIN segments s ON e.segment_id=s.id
            JOIN collections c ON s.collection=c.id
            JOIN embedding_metadata m ON e.id=m.id WHERE c.name=?''',
            (getattr(meta, 'collection_name', '') or 'langchain',)).fetchall()
    finally:
        db.close()
    rows = {}
    for key, field, text, number in result:
        row = rows.setdefault(key, {'id': key})
        row['text' if field == 'chroma:document' else field] = text if text is not None else number
    return sorted(rows.values(), key=lambda row: (row.get('source_file', ''), row.get('para_start', row.get('char_start', 0)), row['id']))


def _join(parts):
    text = ''
    for part in parts:
        if not text:
            text = part
            continue
        # Legacy paragraph chunks overlap. Preserve one occurrence of the overlap.
        overlap = next((size for size in range(min(4000, len(text), len(part)), 24, -1)
                        if text.endswith(part[:size])), 0)
        text += part[overlap:] if overlap else '\n\n' + part
    return text


@lru_cache(maxsize=12)
def _documents(kb_id, path, stamp):
    from ragbot.kb import find_kb
    meta = find_kb(kb_id)
    parent_path = Path(path) / 'parents.json'
    if parent_path.exists():
        raw = json.loads(parent_path.read_text(encoding='utf-8-sig'))
        values = raw.get('parents', {})
        rows = list(values.values()) if isinstance(values, dict) else values
    else:
        rows = _legacy_rows(meta)
    groups = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = str(row.get('source_file') or row.get('source') or '未命名文档')
        item = groups.setdefault(name, {'parts': [], 'seen': set(), 'sections': [], 'hints': []})
        text = str(row.get('text') or '')
        if text and text not in item['seen']:
            item['parts'].append(text); item['seen'].add(text)
            item['sections'].append(str(row.get('section') or '正文'))
        item['hints'].append(row.get('source'))
    output = []
    for name, item in groups.items():
        raw = _raw_source(meta, name, item['hints'])
        text = _read(raw) if raw else _join(item['parts'])
        output.append({'name': name, 'text': text, 'chars': len(text),
                       'sections': list(dict.fromkeys(item['sections'])),
                       'canonical': bool(raw), 'can_remove': parent_path.exists() and meta.profile != 'tabular'})
    return sorted(output, key=lambda row: row['name'])


def documents(kb_id):
    from ragbot.kb import find_kb
    meta = find_kb(kb_id)
    if meta is None:
        raise ValueError('找不到这个知识库')
    folder = Path(meta.path)
    paths = [folder / 'parents.json', folder / 'chroma.sqlite3', folder.parent / '原文_utf8.txt']
    stamp = tuple((p.stat().st_mtime_ns, p.stat().st_size) if p.exists() else (0, 0) for p in paths)
    return meta, _documents(kb_id, str(folder), stamp)


def locate_text(content, quote, start=None, end=None):
    """Return canonical offsets, verifying stored offsets before falling back to text."""
    if start is not None and end is not None and 0 <= start < end <= len(content):
        if not quote or content[start:end].strip() in quote or quote.strip() in content[start:end]:
            return {'start': start, 'end': end, 'method': 'stored'}
    if quote:
        at = content.find(quote.strip())
        if at >= 0:
            return {'start': at, 'end': at + len(quote.strip()), 'method': 'text'}
        # PDFs and old paragraph packers may normalize whitespace differently.
        compact, positions = [], []
        for index, char in enumerate(content):
            if not char.isspace(): compact.append(char); positions.append(index)
        needle = re.sub(r'\s+', '', quote)
        if len(needle) >= 12:
            at = ''.join(compact).find(needle)
            if at >= 0:
                return {'start': positions[at], 'end': positions[at+len(needle)-1]+1, 'method': 'normalized'}
    return None
