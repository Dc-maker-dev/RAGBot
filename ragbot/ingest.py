"""上传文件的只读计划与显式建库桥接，不在导入时启动模型或数据库。

计划保留进程内全文快照及源文件摘要；建库前再次核验，因此界面确认的
内容不会被后来修改的文件偷换。计划仅允许消费一次，失败后也需重新规划。
默认建库须显式传入 embedder，防止上传动作意外触发云端向量请求。
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import tempfile
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path

_BUILD_LOCK = threading.RLock()


@dataclass
class IngestPlan:
    source: str
    extractor: str = ''
    limits: str = ''
    text_preview: str = ''
    doc_type: str = 'unknown'
    confidence: float = 0.
    reasons: list[str] = field(default_factory=list)
    profile_id: str | None = None
    strategy: str | None = None
    chunk_count: int = 0
    chunks: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    blocked: bool = False
    block_reason: str = ''


def _local(path):
    value = str(path)
    if value.startswith(('\\\\', '//')) or '://' in value:
        raise ValueError('仅允许本地文件路径，不读取网络地址或共享路径')
    result = Path(path).resolve()
    if str(result).startswith(('\\\\', '//')):
        raise ValueError('解析后为网络路径，拒绝读取')
    return result


def _digest(plan):
    snapshot = {'plan': asdict(plan), 'text_sha': getattr(plan, '_text_sha', None),
                'source_sha': getattr(plan, '_source_sha', None)}
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True, ensure_ascii=False,
                                     allow_nan=False).encode('utf8')).hexdigest()


def plan_ingest(path, *, reader=None, classifier=None, resolver=None,
                min_confidence: float = .6) -> IngestPlan:
    """只读生成计划；读取、识别、配置或切片失败均返回带原因的阻塞计划。"""
    plan = IngestPlan(source='')
    try:
        plan.source = str(path)
        source = _local(path)
        plan.source = str(source)
        if type(min_confidence) not in (float, int) or not math.isfinite(min_confidence) or not 0 <= min_confidence <= 1:
            raise ValueError('min_confidence 必须在0到1之间')
        ext = source.suffix.lower()
        if ext not in {'.txt', '.md', '.csv', '.pdf', '.docx'}:
            raise ValueError(f'不支持扩展名 {ext or "（无扩展名）"}；.doc/.wps 请先转换为 .docx 或 UTF-8 文本')
        if not source.is_file():
            raise ValueError('本地文件不存在或不是普通文件')
        before = hashlib.sha256(source.read_bytes()).hexdigest()
        if ext in {'.txt', '.md', '.csv'}:
            text = source.read_text(encoding='utf-8-sig')
            plan.extractor = 'plain-text'
        else:
            if reader is None:
                from .attachments import extract_attachment
                reader = extract_attachment
            text, info = reader(source)
            if not isinstance(info, dict) or not isinstance(info.get('limits', ''), str):
                raise ValueError('抽取器 info/limits 格式不正确')
            plan.extractor = 'ooxml' if ext == '.docx' else info.get('extractor', 'pypdf')
            plan.limits = info.get('limits', '')
            if not isinstance(plan.extractor, str):
                raise ValueError('抽取器 extractor 必须为字符串')
        if not isinstance(text, str) or not text.strip():
            raise ValueError('文件未读出有效文本；空文件或扫描件不能直接入库')
        after = hashlib.sha256(source.read_bytes()).hexdigest()
        if before != after:
            raise ValueError('文件在读取期间发生变化，请重新预览')
        plan.text_preview = text[:500]
        if classifier is None:
            from .doc_type import classify
            classifier = classify
        result = classifier(source, text)
        from .doc_type import DOC_TYPES
        if result.type not in DOC_TYPES:
            raise ValueError('分类器返回了未知枚举')
        if type(result.confidence) not in (int, float) or not math.isfinite(result.confidence) or not 0 <= result.confidence <= 1:
            raise ValueError('分类置信度不合法')
        plan.doc_type, plan.confidence = result.type, result.confidence
        if not isinstance(result.reasons, list) or not all(isinstance(v, str) for v in result.reasons):
            raise ValueError('分类理由必须为字符串列表')
        plan.reasons = list(result.reasons)
        if result.type == 'unknown':
            raise ValueError('类型未知，没有对应 profile，暂不能入库')
        if result.confidence < min_confidence:
            raise ValueError(f'分类置信度低于阈值 {min_confidence}，请确认文档类型')
        if resolver is None:
            from .profiles import resolve_by_type
            resolver = resolve_by_type
        profile = resolver(result.type)
        if profile is None or profile.id != result.type:
            raise ValueError('没有匹配的 profile，暂不能入库；不会套用其他类型')
        plan.profile_id = profile.id
        plan.strategy = profile.chunk['strategy']
        chunks = profile.chunker()(text, **profile.chunk.get('params', {}))
        if not isinstance(chunks, list) or not chunks:
            raise ValueError('切片器未返回有效切片，暂不能入库')
        for chunk in chunks[:5]:
            if not isinstance(chunk.text, str) or not isinstance(chunk.meta, dict):
                raise ValueError('切片结果格式不正确')
            plan.chunks.append({'text': chunk.text[:300], 'meta': copy.deepcopy(chunk.meta)})
        plan.chunk_count = len(chunks)
        plan._text = text
        plan._text_sha = hashlib.sha256(text.encode('utf8')).hexdigest()
        plan._source_sha = before
        plan._consumed = False
        plan._digest = _digest(plan)
    except Exception as exc:
        plan.blocked = True
        plan.block_reason = f'{type(exc).__name__}: {exc}'
        plan.warnings.append(plan.block_reason)
    return plan


def build_from_plan(plan, out_dir, *, kb_id, staging=None, builder=None, embedder=None) -> dict:
    """在用户确认后显式执行计划；拒绝覆盖，临时语料始终清理。

    这里只保证同进程单次消费及串行检查，不提供多进程事务；builder 失败后的
    部分输出保留供人工检查，不擅自删除。自定义 builder 的外部行为由调用者负责。
    """
    with _BUILD_LOCK:
        if not isinstance(plan, IngestPlan) or plan.blocked:
            raise ValueError('计划被阻塞，不允许入库')
        if not hasattr(plan, '_text') or _digest(plan) != getattr(plan, '_digest', None):
            raise ValueError('计划缺少原始快照或预览后被修改，请重新规划')
        if (not isinstance(plan._text, str)
                or hashlib.sha256(plan._text.encode('utf8')).hexdigest() != getattr(plan, '_text_sha', None)):
            raise ValueError('计划全文快照已修改，请重新规划')
        if plan._consumed:
            raise ValueError('同一计划已消费，不能重复建库')
        if not isinstance(kb_id, str) or not kb_id.strip():
            raise ValueError('kb_id 不能为空')
        source, out = _local(plan.source), _local(out_dir)
        if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != plan._source_sha:
            raise ValueError('原文件已变化，请重新预览')
        if out == out.parent or out == source or source.is_relative_to(out):
            raise ValueError('输出目录不能为根目录、原文件或原文件的父目录')
        if out.exists() and (not out.is_dir() or any(out.iterdir())):
            raise ValueError('目标目录已存在且非空；为避免重名或覆盖，拒绝建库')
        if builder is None and embedder is None:
            raise ValueError('默认建库须显式传入本地 embedder，不隐式调用云端服务')
        if builder is None:
            from scripts.build_kb import build_kb
            builder = build_kb
        if not callable(builder):
            raise ValueError('builder 必须可调用')
        owned_stage = None
        user_stage = None
        created_stage = False
        staged_file = None
        wrote_stage_file = False
        try:
            if staging is None:
                owned_stage = tempfile.TemporaryDirectory(prefix='ragbot-ingest-')
                stage = Path(owned_stage.name).resolve()
            else:
                stage = _local(staging)
                if stage == stage.parent or out.is_relative_to(stage) or stage.is_relative_to(out) or source.is_relative_to(stage):
                    raise ValueError('staging不能包含原文件或与输出目录嵌套')
                if stage.exists() and (not stage.is_dir() or any(stage.iterdir())):
                    raise ValueError('staging存在同名或其他文件，不改名、不覆盖')
                created_stage = not stage.exists()
                stage.mkdir(parents=True, exist_ok=True)
                user_stage = stage
            filename = source.name if source.suffix.lower() == '.txt' else source.name + '.txt'
            staged_file = stage / filename
            with staged_file.open('x', encoding='utf-8', newline='') as handle:
                wrote_stage_file = True
                handle.write(plan._text)
            plan._consumed = True
            meta = builder(stage, out, kb_id=kb_id, profile=plan.profile_id, embedder=embedder)
            if not isinstance(meta, dict):
                raise ValueError('builder 必须返回 meta 字典')
            return {**meta, 'plan': asdict(plan)}
        finally:
            if owned_stage is not None:
                owned_stage.cleanup()
            elif user_stage is not None:
                if wrote_stage_file and staged_file is not None and staged_file.is_file():
                    staged_file.unlink()
                if created_stage and user_stage.is_dir() and not any(user_stage.iterdir()):
                    user_stage.rmdir()
