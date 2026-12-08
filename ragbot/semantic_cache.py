"""独立、进程内的语义缓存；先核对完整范围，再做余弦匹配。

本模块不创建向量、不读写知识库，也不自动接入问答链路。调用方必须传入
当前库 SHA 和完整范围；旧 SHA 的记录不会跨范围命中，但并不主动清除。
get 的原接口不含新问题文本，因此另提供可选 question 关键字用于审计；
未提供时审计明确记录 None，不能把原问题冒充成新问题。
单一年度不能表达版本对或时间范围，因此 version_diff/timeline 的读写均跳过。
"""
from __future__ import annotations

import copy
import json
import math
import sys
import threading
from collections import OrderedDict, deque
from dataclasses import asdict, dataclass
from numbers import Real


@dataclass(frozen=True)
class CacheScope:
    """不可变的范围身份；未指定年度与任意具体年度严格区分。"""
    kb_id: str
    corpus_sha: str
    intent: str = ''
    region: str = ''
    year: int | None = None
    field: str = ''

    def __post_init__(self):
        for key in ('kb_id','corpus_sha','intent','region','field'):
            value=getattr(self,key)
            if not isinstance(value,str) or (key in ('kb_id','corpus_sha') and not value.strip()):
                raise ValueError(f'CacheScope.{key} 必须是字符串，库身份不能为空')
        if self.year is not None and type(self.year) is not int:
            raise ValueError('CacheScope.year 必须是整数或 None')


def _unit_vector(embedding):
    if isinstance(embedding,(str,bytes,dict)):
        raise ValueError('向量必须是有限实数序列')
    try:
        raw=tuple(embedding)
        if not raw or any(isinstance(v,bool) or not isinstance(v,Real) for v in raw):
            raise ValueError('向量必须是非空实数序列')
        values=tuple(float(v) for v in raw)
        if not all(math.isfinite(v) for v in values):
            raise ValueError('向量不能含 NaN 或无穷值')
        scale=max(abs(v) for v in values)
        if not scale:
            raise ValueError('向量不能全为零')
        norm=math.hypot(*values)
        if math.isfinite(norm) and norm>=sys.float_info.min:
            return tuple(v/norm for v in values)
        # 先缩放，避免合法的大向量求模溢出或极小向量下溢。
        scaled=tuple(v/scale for v in values)
        norm=math.sqrt(math.fsum(v*v for v in scaled))
        return tuple(v/norm for v in scaled)
    except (TypeError,OverflowError) as exc:
        raise ValueError('向量必须是有限实数序列') from exc


def _summary(payload):
    try:
        text=json.dumps(payload,ensure_ascii=False,default=lambda value:f'<{type(value).__name__}>')
    except (TypeError,ValueError):
        text='（payload 摘要不可序列化）'
    return text[:256]


class SemanticCache:
    """有界 LRU 与审计，所有可变状态共用一把锁。

    puts 只计成功写入，rejected 计被审校/拒答/时效门禁拦住的写入；参数错误抛异常
    而不改变计数。命中会刷新 LRU，未命中不会。审计最多保留 max(50,capacity)
    条最近事件，payload 仅记前256字符摘要，完整值仍以防御性副本缓存。
    """
    def __init__(self, capacity: int = 512, threshold: float = .97):
        if type(capacity) is not int or capacity<1:
            raise ValueError('capacity 必须为正整数')
        if isinstance(threshold,bool) or not isinstance(threshold,Real) or not math.isfinite(float(threshold)) or not -1<=threshold<=1:
            raise ValueError('threshold 必须是 [-1,1] 范围内的有限实数')
        self._capacity=capacity
        self._threshold=float(threshold)
        self._lock=threading.RLock()
        self._entries=OrderedDict()
        self._events=deque(maxlen=max(50,capacity))
        self._counters=dict(hits=0,misses=0,puts=0,rejected=0)

    @property
    def capacity(self):
        return self._capacity

    @property
    def threshold(self):
        return self._threshold

    def put(self, scope: CacheScope, question: str, embedding, payload: dict,
            *, verdict_ok: bool = True, refused: bool = False) -> None:
        """只有审校通过且非拒答的结果才写入；不会覆盖现有的安全记录。"""
        if not isinstance(scope,CacheScope):
            raise ValueError('scope 必须是 CacheScope')
        if not isinstance(question,str) or not question.strip() or not isinstance(payload,dict):
            raise ValueError('question 必须是非空字符串，payload 必须是字典')
        if type(verdict_ok) is not bool or type(refused) is not bool:
            raise ValueError('verdict_ok/refused 必须是布尔值')
        vector=_unit_vector(embedding)
        with self._lock:
            if scope.intent in {'version_diff','timeline'}:
                self._counters['rejected']+=1
                self._events.append({'event':'rejected','scope':asdict(scope),'question':question,
                                     'reason':'temporal_intent'})
                return
            if not verdict_ok or refused:
                self._counters['rejected']+=1
                self._events.append({'event':'rejected','scope':asdict(scope),'question':question,
                                     'reason':'refused' if refused else 'verdict_failed'})
                return
            snapshot=copy.deepcopy(payload)
            key=(scope,question)
            self._entries[key]=(vector,snapshot)
            self._entries.move_to_end(key)
            self._counters['puts']+=1
            self._events.append({'event':'put','scope':asdict(scope),'question':question,
                                 'payload_summary':_summary(snapshot)})
            if len(self._entries)>self._capacity:
                evicted,_=self._entries.popitem(last=False)
                self._events.append({'event':'evict','scope':asdict(evicted[0]),'question':evicted[1]})

    def get(self, scope: CacheScope, embedding, *, question: str | None = None) -> dict | None:
        """先比范围、再比维数与相似度，返回完整 payload 的独立副本。"""
        if not isinstance(scope,CacheScope) or (question is not None and not isinstance(question,str)):
            raise ValueError('scope 必须是 CacheScope，question 必须是字符串或 None')
        vector=_unit_vector(embedding)
        with self._lock:
            if scope.intent in {'version_diff','timeline'}:
                self._counters['misses']+=1
                self._events.append({'event':'miss','scope':asdict(scope),'new_question':question,
                                     'reason':'temporal_intent'})
                return None
            winner=None
            best=-math.inf
            for key,(cached,payload) in self._entries.items():
                if key[0]!=scope or len(cached)!=len(vector):
                    continue
                score=min(1.,max(-1.,math.fsum(a*b for a,b in zip(cached,vector))))
                if score>self._threshold and score>best:
                    best,winner=score,key
            if winner is None:
                self._counters['misses']+=1
                self._events.append({'event':'miss','scope':asdict(scope),'new_question':question})
                return None
            payload=self._entries[winner][1]
            self._entries.move_to_end(winner)
            self._counters['hits']+=1
            self._events.append({'event':'hit','scope':asdict(scope),'new_question':question,
                                 'original_question':winner[1],'similarity':best,
                                 'payload_summary':_summary(payload)})
            return copy.deepcopy(payload)

    def audit(self, limit: int = 50) -> list[dict]:
        """返回最近 limit 条事件，按发生顺序排列；调用方修改不影响原日志。"""
        if type(limit) is not int or limit<0:
            raise ValueError('limit 必须是非负整数')
        with self._lock:
            return copy.deepcopy(list(self._events)[-limit:]) if limit else []

    def stats(self) -> dict:
        """返回计数快照，不输出任何命中率或效果估计。"""
        with self._lock:
            return dict(self._counters)

    def clear(self) -> None:
        """清空缓存、审计和计数，使实例回到初始状态。"""
        with self._lock:
            self._entries.clear()
            self._events.clear()
            self._counters=dict(hits=0,misses=0,puts=0,rejected=0)
