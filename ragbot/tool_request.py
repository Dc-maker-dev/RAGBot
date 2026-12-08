"""只解析工具请求，不执行工具；不可信模型文本不能获得调用权限。

parse 要求整个输出只有一个完整的 json 围栏块，JSON 键不可重复且没有
协议外字段。结构可解析但工具名、query 或 k 语义不合法时仍返回请求，
由 validate 提供原因；因此调用方必须在 validate 返回空列表后才考虑执行。
k 缺省在 parse 中补为8，直接构造的请求在 validate 中也按8检查。
冻结 dataclass 只保护属性，args 仍为普通字典；执行前应再次校验当前请求。

A0：``ALLOWED`` 由 ``ragbot.tools.REGISTRY`` 生成，白名单与工具注册表同源；
A1：``decode_object`` 是严格结构层，planner 复用它，不另写宽松解析。
"""
from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from urllib.parse import unquote

from .tools import ALLOWED as _REGISTRY_ALLOWED

# 白名单与工具注册表是同一份数据（A0）：不再维护第二张写死的表。
ALLOWED = _REGISTRY_ALLOWED
_ROOT_KEYS = frozenset({'tool','args'})
# 所有可暴露工具的 args 键的并集；当前只有 retrieve -> {'query','k'}。
_ARG_KEYS = frozenset().union(*ALLOWED.values()) if ALLOWED else frozenset()
_FENCE_LINE = re.compile(r'^\s*(?:`{3,}|~{3,})[^\r\n]*$',re.MULTILINE)
_BLOCK = re.compile(r'^[ \t]*```json[ \t]*\r?\n(?P<body>.*?)\r?\n[ \t]*```[ \t]*(?=\r?$)',re.MULTILINE|re.DOTALL|re.IGNORECASE)
_SCHEME = re.compile(r'(?<![A-Za-z0-9_])[a-z][a-z0-9+.-]*\s*:',re.IGNORECASE)
_DOMAIN = re.compile(r'(?<![A-Za-z0-9_])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+'
                     r'[a-z]{2,63}'
                     r'(?=[/:?#\s]|$)',re.IGNORECASE)


@dataclass(frozen=True)
class ToolRequest:
    """结构不是授权凭证，必须经白名单与参数校验才可交给未来执行器。"""
    tool: str
    args: dict


def _unique_object(pairs):
    result={}
    for key,value in pairs:
        if key in result:
            raise ValueError('JSON存在重复键')
        result[key]=value
    return result


def _reject_constant(value):
    raise ValueError(f'JSON不能含{value}')


def decode_object(text: str) -> dict | None:
    """严格取出**唯一一个** json 围栏里的 JSON 对象。

    只做结构层：要求整段文本恰好两个围栏行、恰好一个 ```json 块、
    根是对象、键不可重复、不允许 NaN/Infinity。任何不合规都返回 None，
    绝不从多个块或不完整对象里猜一个。

    A1 的 planner 复用这一层做计划解析，不另写一套宽松解析（见 planner.py）。
    """
    if not isinstance(text,str):
        return None
    try:
        fences=list(_FENCE_LINE.finditer(text))
        if len(fences)!=2:
            return None
        match=_BLOCK.search(text)
        if match is None:
            return None
        value=json.loads(match.group('body'),object_pairs_hook=_unique_object,
                         parse_constant=_reject_constant)
    except (ValueError,TypeError,RecursionError,OverflowError):
        return None
    return value if isinstance(value,dict) else None


def parse(text: str) -> ToolRequest | None:
    """宁可不解析，也不从多个围栏或不完整对象中猜一个工具请求。"""
    value=decode_object(text)
    if value is None:
        return None
    if (set(value)!=_ROOT_KEYS
            or not isinstance(value['tool'],str) or not isinstance(value['args'],dict)
            or set(value['args'])-_ARG_KEYS):
        return None
    args=dict(value['args'])
    args.setdefault('k',8)
    return ToolRequest(value['tool'],args)


def _has_url(query):
    # 只对URL检测视图做兼容归一化/转义还原，不改写真正的检索字符串。
    view=unicodedata.normalize('NFKC',query)
    for _ in range(2):
        view=unquote(view)
    if _SCHEME.search(view) or re.search(r'\bwww\.',view,re.IGNORECASE) or _DOMAIN.search(view):
        return True
    if re.search(r'(?:^|\s)//\S|\\\\\S',view):
        return True
    for match in re.finditer(r'(?<!\d)(\d{1,3}(?:\.\d{1,3}){3})(?!\d)',view):
        if all(int(part)<=255 for part in match.group(1).split('.')):
            return True
    return False


def validate(request: ToolRequest) -> list[str]:
    """不根据query中的指令推断权限，只检查显式协议与受限参数。"""
    if not isinstance(request,ToolRequest):
        return ['request必须是ToolRequest']
    problems=[]
    if not isinstance(request.tool,str) or request.tool not in ALLOWED:
        problems.append('tool不在白名单：只允许retrieve')
    if not isinstance(request.args,dict):
        return problems+['args必须是字典']
    if set(request.args)-_ARG_KEYS:
        problems.append('args存在协议外字段，只允许query和k')
    query=request.args.get('query')
    if not isinstance(query,str):
        problems.append('query必须是字符串')
    else:
        if not 2<=len(query)<=100 or len(query.strip())<2:
            problems.append('query去首尾空白后至少2字符，原始长度不得超过100字符，且不能为空')
        if any(unicodedata.category(ch) in {'Cc','Cf','Cs','Zl','Zp'} for ch in query):
            problems.append('query不能含换行或Unicode控制字符')
        if _has_url(query):
            problems.append('query不能含URL或网络地址')
    k=request.args.get('k',8)
    if type(k) is not int or not 4<=k<=24:
        problems.append('k必须是4–24之间的整数，不能是bool')
    return problems
