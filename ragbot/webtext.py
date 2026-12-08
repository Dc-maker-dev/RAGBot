"""HTML文本抽取：只保护排版边界，不判断政策标题层级，不访问网络。"""
from __future__ import annotations

from html.parser import HTMLParser
import re

_BLOCK = frozenset(('p', 'div', 'br', 'li', 'tr', 'td', 'th', 'table', 'ul', 'ol',
                    'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'section', 'article',
                    'center', 'tbody', 'thead', 'header', 'footer', 'hr', 'dl', 'dt', 'dd', 'pre'))
_NUMBERED = re.compile(r'^(?:[一二三四五六七八九十百]+、|[（(][一二三四五六七八九十百]+[）)]|\d{1,2}[.．、]|[①②③④⑤⑥⑦⑧⑨⑩])')
_END = tuple('。！？；：.!?;:')


class _Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.hidden: str | None = None

    def handle_starttag(self, tag, attrs):
        if tag in ('script', 'style'):
            self.hidden = tag
        elif not self.hidden and tag in _BLOCK:
            self.parts.append('\n')

    def handle_endtag(self, tag):
        if self.hidden:
            if tag == self.hidden:
                self.hidden = None
        elif tag in _BLOCK:
            self.parts.append('\n')

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def _decode(raw: bytes, encoding: str | None) -> str:
    if encoding is not None:
        return raw.decode(encoding, errors='strict').lstrip('\ufeff')
    last = None
    for codec in ('utf-8-sig', 'gbk', 'gb18030'):
        try:
            return raw.decode(codec, errors='strict')
        except UnicodeDecodeError as exc:
            last = exc
    assert last is not None
    raise last


def _heading(line: str) -> bool:
    # 这里只保留短编号行的换行，绝不据此给ingest增加标题层级。
    return len(line) <= 30 and bool(_NUMBERED.match(line))


def join_broken_lines(text: str) -> str:
    """接回排版断行；保留句末及短编号标题的边界，不判断政策层级。"""
    text = text.replace('\u3000', ' ').replace('\xa0', ' ')
    lines = [re.sub(r'[^\S\n]+', ' ', line).strip() for line in text.splitlines()]
    out: list[str] = []
    buf = ''
    for line in lines:
        if not line:
            continue
        if buf and (buf.endswith(_END) or _heading(buf) or _heading(line)):
            out.append(buf)
            buf = line
        else:
            buf += line
    if buf:
        out.append(buf)
    return '\n'.join(out)


def html_to_text(raw: bytes, encoding: str | None = None) -> str:
    """把HTML原始字节变成带标题边界的正文；正文容器选择由采集方负责。

    传入编码时严格使用；否则依次UTF8/GBK/GB18030，无静默替换字符。
    块标签先断行，行内标签不加空格；再接回被排版拆开的普通句。
    不恢复表格列关系，不删除导航，也不合并PDF阅读顺序。
    """
    parser = _Text()
    parser.feed(_decode(raw, encoding))
    parser.close()
    return join_broken_lines(''.join(parser.parts))


# ---------------------------------------------------------------------------
# 站点导航栏清理（2026-11-17）
# 江苏 2027 的 6 个页面在正文前带了一整段人社厅站点的菜单（"网站无障碍 /
# 网站支持IPV6 / 栏目导航 / 当前位置…/ 点击量："），切出来就是一块约 500 字的
# 噪声片，还会被当作"公告/大纲"召回。这是采集侧该修的，不是检索侧。
# 规则刻意收窄：只在前 1200 字里同时出现两个以上标记才动手，且砍掉前缀超过
# 原文一半就放弃——宁可留一点噪声，也不要把正文切没了。
# ---------------------------------------------------------------------------
_SITE_CHROME = ('网站无障碍', '网站支持IPV6', '栏目导航', '当前位置：', '点击量：')


def strip_site_chrome(text: str, limit: int = 1200) -> str:
    """去掉页面顶部的站点导航；没有标记就原样返回。"""
    if not isinstance(text, str) or not text:
        return text
    head = text[:limit]
    positions = [head.rfind(marker) for marker in _SITE_CHROME if marker in head]
    if len(positions) < 2:
        return text
    cut = max(positions)
    end = text.find('\n', cut)
    if end == -1 or end > limit:
        end = cut
        for marker in _SITE_CHROME:
            if text.startswith(marker, cut):
                end = cut + len(marker)
                break
    rest = text[end:].lstrip(' \t\r\n：:>')
    if not rest or len(rest) < len(text) * 0.5:
        return text
    for marker in _SITE_CHROME[:2]:
        if marker in rest[:limit]:
            return text
    return rest
