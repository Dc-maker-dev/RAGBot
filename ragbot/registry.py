"""库注册表的独立读写器，不在此接入上传、界面或向量库。

目录相对项目根解析，以免调用者切换工作目录后把库指向别处。同路径的
读改写共用进程内锁；固定.tmp独占创建，避免覆盖另一进程遗留的半成品。
不提供跨进程读改写事务，部署多进程时需另加外部互斥。
"""
from __future__ import annotations

import copy
import json
import os
import re
import threading
import warnings
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_PATH = PROJECT_ROOT / 'data/kb_registry.json'
_LOCKS = {}
_LOCKS_LOCK = threading.RLock()


class ValidationIssues(list):
    """保持空列表等于可用；非阻塞提示单独保存在warnings，供界面展示。"""
    def __init__(self, errors=(), notices=()):
        super().__init__(errors)
        self.warnings = list(notices)

    @property
    def errors(self):
        return list(self)


def _path(path):
    return Path(DEFAULT_PATH if path is None else path).resolve()


def _lock(path):
    key = os.path.normcase(str(path))
    with _LOCKS_LOCK:
        return _LOCKS.setdefault(key, threading.RLock())


def _directory(value):
    path = Path(value)
    return path if path.is_absolute() else PROJECT_ROOT / path


def validate(entry: dict) -> list[str]:
    """只把不可用问题放列表；空description通过.warnings提示，不拦截入库。"""
    errors, notices = [], []
    if not isinstance(entry, dict):
        return ValidationIssues(['entry必须是字典'])
    kb_id = entry.get('kb_id')
    if not isinstance(kb_id, str) or re.fullmatch(r'[a-z0-9_]+', kb_id) is None:
        errors.append('kb_id不能为空，且只能含小写字母、数字和下划线')
    directory = entry.get('dir')
    if not isinstance(directory, str) or not directory.strip():
        errors.append('dir必须为非空目录路径')
    elif directory.startswith(('\\\\', '//')) or '://' in directory:
        errors.append('dir只接受本地目录，不访问网络共享或URL')
    else:
        try:
            if not _directory(directory).is_dir():
                errors.append('dir目录不存在或不是目录')
        except (OSError, ValueError):
            errors.append('dir目录路径无效')
    from .doc_type import DOC_TYPES
    if entry.get('profile') not in DOC_TYPES:
        errors.append('profile必须属于doc_type.DOC_TYPES')
    display = entry.get('display_name')
    if not isinstance(display, str) or not display.strip():
        errors.append('display_name必须为非空字符串')
    description = entry.get('description', '')
    if not isinstance(description, str):
        errors.append('description必须为字符串')
    elif not description.strip():
        notices.append('description为空；建议填写库的内容范围，便于选择')
    return ValidationIssues(errors, notices)


def _reject_constant(value):
    raise ValueError(f'注册表不允许非有限JSON常量：{value}')


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'注册表JSON键重复：{key}')
        result[key] = value
    return result


def _document(path):
    if not path.exists():
        return {'schema_version': 1, 'kbs': []}
    try:
        data = json.loads(path.read_text(encoding='utf-8-sig'), parse_constant=_reject_constant,
                          object_pairs_hook=_unique_object)
    except (ValueError, UnicodeError) as exc:
        raise ValueError(f'注册表JSON无效或为空：{path}') from exc
    if (not isinstance(data, dict) or not isinstance(data.get('kbs'), list)
            or ('schema_version' in data and
                (type(data['schema_version']) is not int or data['schema_version'] != 1))):
        raise ValueError('注册表必须包含kbs列表；schema_version可省略，显式指定时必须为1')
    seen = set()
    for entry in data['kbs']:
        if not isinstance(entry, dict) or not isinstance(entry.get('kb_id'), str):
            raise ValueError('注册表kbs条目必须包含kb_id字符串')
        kb_id = entry['kb_id']
        if re.fullmatch(r'[a-z0-9_]+', kb_id) is None or kb_id in seen:
            raise ValueError(f'注册表kb_id无效或重复：{kb_id!r}')
        seen.add(kb_id)
    return data


def load(path=None) -> list[dict]:
    """缺文件返回空列表，坏文件严格报错；不因目录临时不可用而丢弃原记录。"""
    target = _path(path)
    with _lock(target):
        return copy.deepcopy(_document(target)['kbs'])


def _write(path, document):
    payload = json.dumps(document, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + '.tmp')
    created = False
    try:
        with temporary.open('x', encoding='utf8', newline='') as handle:
            created = True
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        if created and temporary.exists():
            temporary.unlink()


def add(entry: dict, *, path=None, overwrite=False) -> dict:
    """写前重读并合并条目，避免新调用者抹去owner等未来扩展字段。"""
    if not isinstance(entry, dict):
        raise ValueError('entry必须为字典')
    target = _path(path)
    with _lock(target):
        data = _document(target)
        candidate = copy.deepcopy(entry)
        existing = next((i for i, row in enumerate(data['kbs']) if row['kb_id'] == candidate.get('kb_id')), None)
        if existing is not None:
            if not overwrite:
                raise ValueError(f'kb_id已存在：{candidate["kb_id"]}')
            candidate = {**data['kbs'][existing], **candidate}
        issues = validate(candidate)
        if issues:
            raise ValueError('；'.join(issues))
        for notice in issues.warnings:
            warnings.warn(notice, UserWarning, stacklevel=2)
        if existing is None:
            data['kbs'].append(candidate)
        else:
            data['kbs'][existing] = candidate
        _write(target, data)
        return copy.deepcopy(candidate)


def remove(kb_id: str, *, path=None) -> bool:
    """只删除清单条目，绝不删除对应库目录。"""
    if not isinstance(kb_id, str) or re.fullmatch(r'[a-z0-9_]+', kb_id) is None:
        raise ValueError('kb_id无效')
    target = _path(path)
    with _lock(target):
        data = _document(target)
        rows = [row for row in data['kbs'] if row['kb_id'] != kb_id]
        if len(rows) == len(data['kbs']):
            return False
        data['kbs'] = rows
        _write(target, data)
        return True
