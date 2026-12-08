"""Isolated three-level cache. Caller supplies authoritative kb identity and scope."""
import copy
import json
import math
import sqlite3
import threading
from collections import OrderedDict
from pathlib import Path

from .contracts import INTENTS


def _key(scope):
    return json.dumps(scope, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(',', ':'))


def _vector(vector):
    values = tuple(float(x) for x in vector)
    if not values or not all(math.isfinite(x) for x in values):
        raise ValueError('Invalid embedding')
    norm = math.hypot(*values)
    if not math.isfinite(norm) or not norm:
        raise ValueError('Invalid embedding norm')
    return tuple(x / norm for x in values)


class Cache:
    """C0/C2 bounded RAM, C1 SQLite. Use one instance per process; close explicitly.

    命名：C 是 Cache（C0 进程内存 / C1 磁盘 / C2 语义），L 是 Layer（调度档位
    L0–L3）。2026-11-17 之前两边都叫 L0/L1/L2，汇报时会混；这里只改叫法与文档，
    `hits_l0` / `get_l1` 等字段名保持不变（已落盘日志和测试都依赖它们）。

    Include user/ACL, embedding model, region/year, field/attr in scope where relevant.
    A caller must not reuse the same kb_id for different corpora simultaneously.
    """
    def __init__(self, path=':memory:', capacity=256, threshold=.97):
        if not 0.97 <= threshold <= 1 or capacity < 1:
            raise ValueError('Unsafe threshold/capacity')
        if str(path) != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute('CREATE TABLE IF NOT EXISTS corpora (kb TEXT PRIMARY KEY, sha TEXT NOT NULL)')
        self._db.execute('CREATE TABLE IF NOT EXISTS answers (kb TEXT, sha TEXT, query TEXT, scope TEXT, value TEXT, PRIMARY KEY(kb,sha,query,scope))')
        self._db.commit()
        self._lock = threading.RLock()
        self._l0, self._l2 = OrderedDict(), OrderedDict()
        self.capacity, self.threshold = capacity, threshold
        self._stats = dict(requests=0, hits_l0=0, hits_l1=0, hits_l2=0, saved_calls=0, saved_seconds=0.)

    def _activate(self, kb_id, corpus_sha):
        if not isinstance(kb_id, str) or not kb_id or not isinstance(corpus_sha, str) or not corpus_sha:
            raise ValueError('kb_id and corpus_sha required')
        row = self._db.execute('SELECT sha FROM corpora WHERE kb=?', (kb_id,)).fetchone()
        if row is None or row[0] != corpus_sha:
            with self._db:
                self._db.execute('DELETE FROM answers WHERE kb=?', (kb_id,))
                self._db.execute('INSERT OR REPLACE INTO corpora VALUES (?,?)', (kb_id, corpus_sha))
            for cache in (self._l0, self._l2):
                for key in list(cache):
                    if key[0] == kb_id:
                        del cache[key]

    def _put(self, cache, key, value):
        cache[key] = copy.deepcopy(value)
        cache.move_to_end(key)
        while len(cache) > self.capacity:
            cache.popitem(last=False)

    def _hit(self, level, calls, seconds):
        self._stats[f'hits_{level}'] += 1
        self._stats['saved_calls'] += calls
        self._stats['saved_seconds'] += seconds

    def put_l0(self, kb_id, query, scope, corpus_sha, value):
        with self._lock:
            self._activate(kb_id, corpus_sha)
            self._put(self._l0, (kb_id, query, _key(scope)), value)

    def get_l0(self, kb_id, query, scope, corpus_sha, *, saved_calls=0, saved_seconds=0):
        with self._lock:
            self._activate(kb_id, corpus_sha)
            self._stats['requests'] += 1
            key = (kb_id, query, _key(scope))
            if key not in self._l0:
                return None
            self._hit('l0', saved_calls, saved_seconds)
            self._l0.move_to_end(key)
            return copy.deepcopy(self._l0[key])

    def put_l1(self, kb_id, query, scope, corpus_sha, answer):
        value = _key(answer)
        with self._lock:
            self._activate(kb_id, corpus_sha)
            with self._db:
                self._db.execute('INSERT OR REPLACE INTO answers VALUES (?,?,?,?,?)',
                                 (kb_id, corpus_sha, query, _key(scope), value))

    def get_l1(self, kb_id, query, scope, corpus_sha, *, saved_calls=0, saved_seconds=0):
        with self._lock:
            self._activate(kb_id, corpus_sha)
            self._stats['requests'] += 1
            row = self._db.execute('SELECT value FROM answers WHERE kb=? AND sha=? AND query=? AND scope=?',
                                   (kb_id, corpus_sha, query, _key(scope))).fetchone()
            if row is None:
                return None
            self._hit('l1', saved_calls, saved_seconds)
            return json.loads(row[0])

    def put_l2(self, kb_id, query, scope, corpus_sha, vector, answer, *, intent, temporal=False):
        if intent not in INTENTS:
            raise ValueError('Unknown intent')
        with self._lock:
            self._activate(kb_id, corpus_sha)
            # Adjacent version/year questions are deceptively close in vector space.
            if temporal or intent in {'version_diff', 'timeline'}:
                return False
            self._put(self._l2, (kb_id, _key(scope), intent, query), (_vector(vector), answer))
            return True

    def get_l2(self, kb_id, scope, corpus_sha, vector, *, intent, temporal=False, saved_calls=0, saved_seconds=0):
        if intent not in INTENTS:
            raise ValueError('Unknown intent')
        with self._lock:
            self._activate(kb_id, corpus_sha)
            self._stats['requests'] += 1
            if temporal or intent in {'version_diff', 'timeline'}:
                return None
            query = _vector(vector)
            prefix = (kb_id, _key(scope), intent)
            best_key, score = None, -1.
            for key, (cached, _) in self._l2.items():
                if key[:3] != prefix or len(cached) != len(query):
                    continue
                similarity = sum(x * y for x, y in zip(cached, query))
                if similarity >= self.threshold and similarity > score:
                    best_key, score = key, similarity
            if best_key is None:
                return None
            self._hit('l2', saved_calls, saved_seconds)
            self._l2.move_to_end(best_key)
            return copy.deepcopy(self._l2[best_key][1])

    def stats(self):
        with self._lock:
            result = dict(self._stats)
            result['hit_rate'] = sum(result[f'hits_{level}'] for level in ('l0', 'l1', 'l2')) / max(1, result['requests'])
            return result

    def close(self):
        with self._lock:
            self._db.close()
