# -*- coding: utf-8 -*-
"""按用户注入智谱 API Key。

服务器自己的 .env 是兜底；登录用户可以在设置里填自己的 Key。
ContextVar 只影响当前请求线程；并发请求不会串号。
"""
from __future__ import annotations

import os
from contextlib import contextmanager
from contextvars import ContextVar

_API_KEY: ContextVar = ContextVar("ragbot_zhipu_api_key", default=None)


def current_api_key() -> str:
    return (_API_KEY.get() or os.environ.get("ZHIPUAI_API_KEY") or "").strip()


@contextmanager
def use_api_key(key: str | None):
    token = _API_KEY.set((key or "").strip() or None)
    try:
        yield
    finally:
        _API_KEY.reset(token)


def mask_key(key: str) -> str:
    key = (key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "****"
    return key[:4] + "****" + key[-4:]
