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
# 菜单项按“整行完全相等”过滤；正文里出现这些词不会被误删。
_SITE_NAV_LINES = frozenset({
    '网站无障碍', '网站支持IPV6', '省政务服务', '我要看', '我要办', '我要问', '更多',
    '栏目导航', '首页', '资讯中心', '政务公开', '政务服务', '政民互动', '业务子网',
    '专题专栏', '移动应用', '要闻动态', '公示公告', '就业创业', '社会保险',
    '人才人事', '劳动关系', '政策解读', '个人求职登记', '流动人员人事档案证明出具',
    '省海外高层次人才居住证申领', '劳动人事争议调解申请', '劳动保障监察投诉登记',
    '劳动保障监察举报登记', '厅长信箱', '劳动维权', '网上咨询', '行政许可/行政处罚公示',
})
_FONT_LINE = re.compile(r'^字体\s*[:：]\s*\[\s*小\s*中\s*大\s*\]$')
_EMPTY_META = re.compile(r'^(?:来源|点击量)\s*[:：]\s*$')


def _is_site_nav_line(line: str) -> bool:
    value = line.strip()
    if not value:
        return False
    if value in _SITE_NAV_LINES:
        return True
    if value.startswith(('当前位置：', '当前位置:')) or value.startswith('>'):
        return True
    if _FONT_LINE.match(value) or _EMPTY_META.match(value):
        return True
    return (' > ' in value and len(value) < 200
            and ('首页' in value or '新闻中心' in value or '专题' in value))

def strip_site_chrome(text: str, limit: int = 1200) -> str:
    """去掉页面顶部的站点导航；没有标记就原样返回。

    按“整行”删除菜单项，而不是从最后一个标记一刀切——江苏 2027 的
    6 个前言切片很短，一刀切会把标题和发布日期一起切掉。只在前 1200 字
    出现两个以上标记时启动，且清理后正文太短就放弃。
    """
    if not isinstance(text, str) or not text:
        return text
    head = text[:limit]
    if sum(marker in head for marker in _SITE_CHROME) < 2:
        return text
    out: list[str] = []
    removed = 0
    for line in text.splitlines():
        value = line.strip()
        if _is_site_nav_line(line):
            removed += 1
            continue
        if '相关文件' in value and len(out) == 0:
            # 江苏站点的第一行是“厅名 相关文件 公告标题”，只保留标题。
            value = value.split('相关文件', 1)[1].strip(' ：:')
            if value:
                out.append(value)
            removed += 1
            continue
        out.append(line)
    cleaned = chr(10).join(out).strip()
    if removed < 2 or len(cleaned) < max(20, int(len(text) * 0.05)):
        return text
    # 同一标题可能同时出现在页头和面包屑后面，保留第一处。
    title = next((line.strip() for line in out if line.strip()), '')
    if title:
        seen_title = False
        deduped = []
        for line in out:
            if line.strip() == title:
                if seen_title:
                    continue
                seen_title = True
            deduped.append(line)
        cleaned = chr(10).join(deduped).strip()
    if any(marker in cleaned[:limit] for marker in _SITE_CHROME):
        return text
    return cleaned
