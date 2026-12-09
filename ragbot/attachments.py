"""本地附件文本提取；不安装依赖、不访问网络、不执行 Office 宏。"""
from __future__ import annotations

from pathlib import Path
import re
import shutil
import subprocess
from xml.etree import ElementTree as ET
from zipfile import ZipFile, is_zipfile

from ragbot.webtext import join_broken_lines, strip_word_fields


class UnsupportedAttachment(ValueError):
    pass

# ---------------------------------------------------------------------------
# PDF：优先用 PyMuPDF 取正文，并按 PDF 目录注入章节标题（2026-12-08）。
# 学术论文的标题往往没有编号，pypdf 又容易把双栏正文和标题揉在一行；
# 目录（TOC）是作者/排版方留下的可靠结构，用它把「# 方法 / ## 子节」标出来，
# heading_tree 才能切出带章节元数据的片段。没有目录的 PDF 退回纯文本。
# ---------------------------------------------------------------------------
_NL = chr(10)


def _pdf_norm(value: str) -> str:
    return re.sub(r'\s+', '', value).casefold().strip(' .:：')


def _pdf_find(lines, target: str):
    """返回 (行号, 占用行数)；标题可能折成 2–3 行。"""
    if not target:
        return None
    for i, line in enumerate(lines):
        if _pdf_norm(line) == target:
            return i, 1
    for span in (2, 3):
        for i in range(len(lines) - span + 1):
            joined = _pdf_norm(''.join(lines[i:i + span]))
            if joined == target:
                return i, span
    for i, line in enumerate(lines):
        norm = _pdf_norm(line)
        if len(target) >= 8 and norm.startswith(target) and len(norm) <= len(target) + 12:
            return i, 1
    return None


def _pdf_ensure(text: str, line_text: str, marker: str) -> str:
    target = _pdf_norm(line_text)
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if _pdf_norm(line) == target:
            lines[i] = marker
            return _NL.join(lines)
    return text


def _pdf_cut(text: str, markers) -> str:
    for i, line in enumerate(text.splitlines()):
        if line.strip() in markers:
            return _NL.join(text.splitlines()[:i])
    return text


def _pdf_join_body(block: str) -> str:
    """英文 PDF 的换行在词与词之间，拼接时要补空格；中文则不能补。"""
    lines = [' '.join(line.split()) for line in block.splitlines()]
    buf = ''
    for line in lines:
        if not line:
            continue
        if re.fullmatch(r'\d{1,4}', line) or line.startswith('www.'):
            continue
        if not buf:
            buf = line
            continue
        prev, nxt = buf[-1], line[0]
        ascii_left = prev.isascii() and (prev.isalnum() or prev in ',;:)]%')
        ascii_right = nxt.isascii() and (nxt.isalnum() or nxt in '([%')
        buf += (' ' if ascii_left and ascii_right else '') + line
    return buf


def _pdf_join_sections(text: str) -> str:
    parts = re.split(r'(?m)^(#{1,3} .+)$', text)
    out = []
    for part in parts:
        if not part:
            continue
        if re.match(r'^#{1,3} ', part):
            out.append(part.strip())
        else:
            out.append(_pdf_join_body(part))
    return _NL.join(item for item in out if item.strip())


def _pdf_marked_text(path: Path):
    import fitz

    doc = fitz.open(path)
    toc = doc.get_toc()
    by_page = {}
    for level, title, page in toc:
        if level <= 1:
            continue
        by_page.setdefault(page, []).append((level, title))
    pages = []
    for n in range(1, doc.page_count + 1):
        lines = doc[n - 1].get_text('text').splitlines()
        markers = {}
        for level, title in by_page.get(n, []):
            found = _pdf_find(lines, _pdf_norm(title))
            if found is not None:
                markers.setdefault(found[0], (level, title, found[1]))
        out = []
        skip = 0
        for i, line in enumerate(lines):
            if skip:
                skip -= 1
                continue
            if i in markers:
                level, title, span = markers[i]
                prefix = '#' if level == 2 else '##' if level == 3 else '###'
                out.append(prefix + ' ' + title)
                skip = span - 1
            else:
                out.append(line)
        pages.append(_NL.join(out))
    text = _NL.join(pages)
    # Lancet 类论文的 Summary / Research in context 盒不在目录里，单独补标记。
    text = _pdf_ensure(text, 'Summary', '# Summary')
    text = _pdf_ensure(text, 'Abstract', '# Abstract')
    text = _pdf_ensure(text, '摘要', '# 摘要')
    text = _pdf_ensure(text, 'Research in context', '## Research in context')
    for title in ('Evidence before this study', 'Added value of this study',
                  'Implications of all the available evidence'):
        text = _pdf_ensure(text, title, '### ' + title)
    # 参考文献和致谢是格式噪声，不参与检索。
    text = _pdf_cut(text, ('# References', '# Acknowledgments'))
    text = _pdf_join_sections(text)
    return text, {'extractor': 'pymupdf ' + getattr(fitz, '__version__', ''),
                  'pages': doc.page_count, 'sections': len(by_page)}


def extract_attachment(path: Path) -> tuple[str, dict]:
    path = Path(path)
    ext = path.suffix.lower()
    if ext == '.pdf':
        try:
            marked, info = _pdf_marked_text(path)
        except Exception:
            marked, info = '', {}
        # 只有带目录的 PDF 才走「目录注入标题」的新路径；没有目录的旧 PDF
        # 继续用 pypdf，保持逐字不丢（2025 政策大纲 PDF 的回归用例依赖这一点）。
        if marked.strip() and info.get('sections'):
            info['limits'] = ('未做OCR；表格/图形列关系不能由文本提取保证；'
                              '按 PDF 目录注入章节标题，参考文献与致谢不入库')
            return marked, info
        import pypdf
        pages, removed = [], []
        for n, page in enumerate(pypdf.PdfReader(path).pages, 1):
            lines = (page.extract_text() or '').splitlines()
            nonempty = [i for i, line in enumerate(lines) if line.strip()]
            # 只删页首/页尾且恰好等于本页号的独立行，绝不全局删裸数字。
            edges = set(nonempty[:1] + nonempty[-1:])
            keep = []
            for i, line in enumerate(lines):
                token = line.strip()
                if i in edges and token in (str(n), f'第 {n} 页', f'第{n}页'):
                    removed.append({'page': n, 'line': i, 'text': line})
                else:
                    keep.append(line)
            if not any(x.strip() for x in keep):
                raise UnsupportedAttachment(f'PDF第{n}页无可提取文字；不做OCR')
            pages.append('\n'.join(keep))
        text = join_broken_lines('\n'.join(pages))
        return text, {'extractor': f'pypdf {pypdf.__version__}', 'pages': len(pages),
                      'removed_page_numbers': removed,
                      'limits': '未做OCR；图形/表格列关系不能由文本提取保证，需人工核对'}
    if ext in ('.docx', '.wps'):
        if not is_zipfile(path):
            raise UnsupportedAttachment('非OOXML ZIP格式，不以粗糙解码处理WPS')
        with ZipFile(path) as z:
            try:
                root = ET.fromstring(z.read('word/document.xml'))
            except KeyError as exc:
                raise UnsupportedAttachment('缺少word/document.xml') from exc
        ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
        paragraphs = [''.join(t.text or '' for t in p.findall('.//w:t', ns))
                      for p in root.findall('.//w:p', ns)]
        return strip_word_fields(join_broken_lines(chr(10).join(paragraphs))), {
            'extractor': 'stdlib zipfile + ElementTree OOXML',
            'limits': '仅正文段落文字；不承诺图形/页眉页脚/表格列关系'}
    if ext == '.doc':
        antiword = shutil.which('antiword')
        if antiword:
            run = subprocess.run([antiword, '-m', 'UTF-8.txt', str(path.resolve())],
                                 capture_output=True, timeout=60, check=True)
            return join_broken_lines(run.stdout.decode('utf-8', errors='strict')), {
                'extractor': 'antiword', 'stderr': run.stderr.decode('utf-8', errors='replace')}
        tools = {name: shutil.which(name) for name in ('antiword', 'soffice', 'libreoffice')}
        raise UnsupportedAttachment(f'本机工具探测：{tools}；未安装、未执行GUI/宏、未粗糙解码')
    raise UnsupportedAttachment(f'不支持扩展名：{ext}')
