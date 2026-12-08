# -*- coding: utf-8 -*-
"""从流式 JSON 里把 answer 字段一点点抠出来。

为什么需要这个（2026-12-06）：

界面为了拿到「后续问题建议」，让模型一次性输出一个 JSON：
    {"answer": "...", "suggestions": {...}}
但这样一来，用户要等整个 JSON 生成完才能看到第一个字——
明明模型已经在往外吐字了，界面上还是「正在思考」。

这个类只做一件事：吃进原始片段，吐出 answer 值里新增的那段文字。
它不解析完整 JSON、不碰 suggestions，解析不出来时安静地什么都不吐，
由调用方在最后用完整文本兜底——流式只影响「先看到什么」，不影响最终答案。
"""
from __future__ import annotations

_KEY = '"answer"'
_BS = chr(92)
_WS = {" ", chr(10), chr(13), chr(9)}
_ESCAPES = {"n": chr(10), "t": chr(9), "r": chr(13), '"': '"', _BS: _BS, "/": "/"}


class AnswerStream:
    """增量抽出 JSON 里的 answer 字符串；用法：feed(piece) -> 新增文本。"""

    def __init__(self) -> None:
        self.raw = ""
        self.emitted = 0
        self.done = False

    def feed(self, piece: str) -> str:
        if not piece or self.done:
            return ""
        self.raw += piece
        text = self._answer_so_far()
        if len(text) <= self.emitted:
            return ""
        delta = text[self.emitted:]
        self.emitted = len(text)
        return delta

    def _answer_so_far(self) -> str:
        start = self.raw.find(_KEY)
        if start < 0:
            return ""
        colon = self.raw.find(":", start + len(_KEY))
        if colon < 0:
            return ""
        index = colon + 1
        while index < len(self.raw) and self.raw[index] in _WS:
            index += 1
        if index >= len(self.raw) or self.raw[index] != '"':
            return ""
        index += 1
        out = []
        while index < len(self.raw):
            char = self.raw[index]
            if char == _BS:
                if index + 1 >= len(self.raw):
                    break
                nxt = self.raw[index + 1]
                if nxt == "u":
                    if index + 6 > len(self.raw):
                        break
                    index += 6
                    continue
                out.append(_ESCAPES.get(nxt, ""))
                index += 2
                continue
            if char == '"':
                self.done = True
                break
            out.append(char)
            index += 1
        return "".join(out)
