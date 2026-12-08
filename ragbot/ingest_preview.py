"""Read-only local upload preview. No extraction service, model, embedding or DB."""
from __future__ import annotations

import copy
import math
from dataclasses import dataclass,field
from pathlib import Path


@dataclass
class Preview:
    path: str
    type: str = 'unknown'
    confidence: float = 0.
    profile_id: str | None = None
    strategy: str | None = None
    chunk_count: int = 0
    chunks: list[dict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def preview(path, *, classifier=None, profile_resolver=None) -> Preview:
    result=Preview(path=str(path))
    if str(path).startswith(('\\\\','//')) or '://' in str(path):
        result.warnings.append('仅支持本地文件预览，不读取网络地址或共享路径')
        return result
    local=Path(path)
    if local.suffix.lower() not in {'.txt','.md','.csv'}:
        result.warnings.append(f'暂不支持扩展名{local.suffix or "（无）"}，本轮不做PDF或其他格式解析')
        return result
    try:
        text=local.read_text(encoding='utf-8-sig')
    except UnicodeError:
        result.warnings.append('UTF-8解码失败，请转换编码后重试；未忽略或替换原文字节')
        return result
    except OSError as exc:
        result.warnings.append(f'文件读取失败：{type(exc).__name__}')
        return result
    if not text.strip():
        result.warnings.append('文件为空，没有对应 profile，暂不能入库')
        return result
    if classifier is None:
        from .doc_type import classify
        classifier=classify
    if profile_resolver is None:
        from .profiles import resolve_by_type
        profile_resolver=resolve_by_type
    try:
        from .doc_type import DOC_TYPES
        classification=classifier(local,text)
        if (classification.type not in DOC_TYPES or type(classification.confidence) not in (int,float)
                or not math.isfinite(classification.confidence) or not 0<=classification.confidence<=1):
            raise ValueError('Invalid classification')
        result.type=classification.type
        result.confidence=classification.confidence
    except Exception as exc:
        result.warnings.append(f'类型识别失败：{type(exc).__name__}；没有对应 profile，暂不能入库')
        return result
    if result.type=='unknown':
        result.warnings.append('类型未知，没有对应 profile，暂不能入库；请人工确认类型')
        return result
    if result.confidence<.6:
        result.warnings.append('类型识别置信度偏低，请人工确认；当前结果仅为预览')
    try:
        profile=profile_resolver(result.type)
    except Exception as exc:
        result.warnings.append(f'profile解析失败：{type(exc).__name__}；暂不能入库')
        return result
    if profile is None:
        result.warnings.append('没有对应 profile，暂不能入库')
        return result
    if getattr(profile,'id',None)!=result.type:
        result.warnings.append('profile与识别类型不匹配，暂不能入库；未套用其他类型')
        return result
    result.profile_id=profile.id
    try:
        strategy=profile.chunk['strategy']
        chunks=profile.chunker()(text,**profile.chunk.get('params',{}))
        if not isinstance(strategy,str) or not isinstance(chunks,list):
            raise ValueError('Invalid chunker result')
        samples=[]
        for chunk in chunks[:5]:
            if not isinstance(chunk.text,str) or not isinstance(chunk.meta,dict):
                raise ValueError('Invalid Chunk')
            samples.append({'text':chunk.text[:300],'meta':copy.deepcopy(chunk.meta)})
    except Exception as exc:
        result.warnings.append(f'切片预览失败：{type(exc).__name__}；暂不能入库')
        return result
    result.strategy=strategy
    result.chunk_count=len(chunks)
    result.chunks=samples
    if not chunks:
        result.warnings.append('当前策略没有产生切片，暂不能入库；请检查文档结构和profile')
    return result
