# -*- coding: utf-8 -*-
"""把底层异常翻译成人能看懂的一句话。

为什么单独一个模块（2026-11-24，C6）：
    原来界面直接把 `str(exc)` 甩给用户，出现的是
    `APIStatusError: Error code: 1113` 或 `UNEXPECTED_EOF_WHILE_READING`——
    用户只知道"坏了"，不知道是欠费、网络，还是自己传的文件有问题。

设计：只做**分类 + 建议**，不改异常的传播；调用方决定是否显示、是否可重试。
"""
from __future__ import annotations

# 关键词按「越具体越靠前」排列
_RULES = [
    ("balance", ("1113", "余额不足", "insufficient balance", "quota exceeded",
                 "arrearage"), "账户余额不足或配额用尽", "充值/换 key 后再试；这一步不会自动重试"),
    ("rate", ("429", "rate limit", "too many requests", "api reach limit"),
     "请求太频繁，被限流了", "歇一分钟再试；批量任务把 workers 调小"),
    ("auth", ("401", "403", "invalid api key", "unauthorized", "authentication"),
     "API Key 无效或无权限", "检查 .env 里的 ZHIPUAI_API_KEY 是否过期"),
    ("network", ("ssl", "eof", "timeout", "timed out", "connect", "connection",
                 "proxy", "getaddrinfo", "name resolution"),
     "网络连接中断或超时", "多半是瞬时故障，可以直接重试；持续失败先检查代理"),
    ("file", ("unsupported", "no such file", "decode", "unicode", "permission denied",
              "is a directory"), "文件读不了或格式不支持", "确认是 UTF-8 文本；扫描版 PDF 需要 OCR"),
    ("model", ("json", "parse", "empty response", "返回格式"),
     "模型返回的不是预期格式", "重试一次；连续出现说明提示词或超时设置要调"),
]


def explain(exc: BaseException) -> dict:
    """返回 {"kind", "message", "hint", "retry", "detail"}。"""
    text = f"{type(exc).__name__}: {exc}".lower()
    for kind, words, message, hint in _RULES:
        if any(word.lower() in text for word in words):
            return {"kind": kind, "message": message, "hint": hint,
                    "retry": kind in ("network", "rate", "model"),
                    "detail": str(exc)[:300]}
    return {"kind": "unknown", "message": "出了个没分类的错误",
            "hint": "把下面这行原文发给维护者", "retry": False,
            "detail": f"{type(exc).__name__}: {str(exc)[:300]}"}


def short(exc: BaseException) -> str:
    """一行版：给界面直接用。"""
    info = explain(exc)
    tail = "（可重试）" if info["retry"] else ""
    return f"{info['message']}{tail}：{info['hint']}"


__all__ = ["explain", "short"]
