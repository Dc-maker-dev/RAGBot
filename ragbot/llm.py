"""大模型对话 —— 直接调智谱 SDK，不套 LangChain。

为什么不用 LangChain 的链？
  链（chain）把 Prompt、检索、模型串成一根管道，写起来短，但 debug 时
  你不知道中间哪一步出了问题，报错信息也看不懂。
  我们这里就几十行，每一步都看得见，更适合入门和答辩讲解。
"""
import json
import os
import time
from typing import Iterator, List, Dict

from zhipuai import ZhipuAI

from .config import LLM_MODEL

from contextlib import contextmanager
from contextvars import ContextVar

# 流式片段出口：界面想边说边看，就在这里挂一个回调；
# 没人挂的时候（评测、单测、CLI）行为完全不变。
_TOKEN_SINK: ContextVar = ContextVar("ragbot_token_sink", default=None)

# 模型档位由「设置 → 问答偏好」按请求注入。不传时仍是 config 里的默认模型，
# 评测和脚本的行为完全不变。
_MODEL_OVERRIDE: ContextVar = ContextVar("ragbot_model_override", default=None)


@contextmanager
def use_model(name):
    token = _MODEL_OVERRIDE.set(name or None)
    try:
        yield
    finally:
        _MODEL_OVERRIDE.reset(token)


def current_model() -> str:
    return _MODEL_OVERRIDE.get() or LLM_MODEL


class GenerationCancelled(Exception):
    """用户点了「停止」：流式出口抛出它，把生成就地掐断，不退回一次性调用。"""


@contextmanager
def capture_tokens(callback):
    token = _TOKEN_SINK.set(callback)
    try:
        yield
    finally:
        _TOKEN_SINK.reset(token)


def token_sink():
    return _TOKEN_SINK.get()


# 超时是必须的（2026-11-18 凌晨踩到）：智谱 SDK 默认不设超时，
# 一次请求挂住会让整批评测停在那里，CPU 0%、连接还在、日志不动。
# 120 秒对正常调用（3–20 秒）足够宽松；SDK 层的重试关掉，
# 由 chat_once 自己的指数退避统一负责，避免 4×3 次叠加。
REQUEST_TIMEOUT = 120.0


def _client() -> ZhipuAI:
    from .credentials import current_api_key

    key = current_api_key()
    if not key:
        raise RuntimeError("没有配置智谱 API Key：请在设置里填写，或在 .env 里设置 ZHIPUAI_API_KEY")
    return ZhipuAI(api_key=key, timeout=REQUEST_TIMEOUT, max_retries=0)


def chat_stream(messages: List[Dict[str, str]], model: str | None = None) -> Iterator[str]:
    """流式对话：一个字一个字地吐出来，界面体验好。

    messages 格式：[{"role": "system"/"user"/"assistant", "content": "..."}]
    """
    resp = _client().chat.completions.create(
        model=model or current_model(),
        messages=messages,
        stream=True,
        temperature=0.1,      # 低温度 = 更稳定、更少胡说，问答场景要这个
    )
    for chunk in resp:
        piece = chunk.choices[0].delta.content
        if piece:              # 最后一个 chunk 的 content 是 None，跳过
            yield piece


def _record_usage(model: str, resp) -> None:
    """记一笔用量（B9）：不参与回答，坏掉也不影响主流程。"""
    try:
        usage = getattr(resp, "usage", None)
        prompt = int(getattr(usage, "prompt_tokens", 0) or 0)
        completion = int(getattr(usage, "completion_tokens", 0) or 0)
        if not (prompt or completion):
            return
        from pathlib import Path

        from . import config

        path = Path(config.LOG_DIR) / "llm_usage.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
                                 "model": model, "prompt_tokens": prompt,
                                 "completion_tokens": completion},
                                ensure_ascii=False) + chr(10))
    except Exception:                                            # noqa: BLE001
        pass


def chat_once(messages: List[Dict[str, str]], model: str | None = None,
              retries: int = 4, temperature: float | None = None) -> str:
    """非流式对话：一次拿到完整回答。评测脚本里用它更方便。

    ⚠️ **带重试**（2026-09-22 加）

       长跑评测时遇到过一次：
           httpcore.ConnectError: [SSL: UNEXPECTED_EOF_WHILE_READING]
       和 API 的连接**偶发被中断**（跑了几十题之后突然断）。

       后果很严重：**一次网络抖动就让跑了 20 分钟的评测整体挂掉**，
       而重试几乎总能成功 —— 因为它是瞬时故障，不是请求本身有问题。

       所以这里必须重试，而且**指数退避**（1s / 2s / 4s），
       免得服务端真有问题时被我们连着重试打爆。

    ⚠️ **为什么只给 `chat_once` 加、不给 `chat_stream` 加**：
       流式已经在往外吐字了，中途失败再重试会**把内容吐两遍**。
       流式的容错要靠界面层（已经吐出去的收不回来），不是在这里。
    """
    last: Exception | None = None
    for attempt in range(retries):
        try:
            resp = _client().chat.completions.create(
                model=model or current_model(),
                messages=messages,
                temperature=0.1 if temperature is None else temperature,
            )
            _record_usage(model or current_model(), resp)
            return resp.choices[0].message.content
        except Exception as e:                              # noqa: BLE001
            last = e
            if attempt == retries - 1:
                break
            wait = 2 ** attempt                             # 1s / 2s / 4s
            print(f"  ⚠️ 调用失败（第 {attempt + 1}/{retries} 次），"
                  f"{wait} 秒后重试：{type(e).__name__}", flush=True)
            time.sleep(wait)
    raise RuntimeError(f"重试 {retries} 次仍失败：{type(last).__name__}: {last}") from last


# ---------- 多轮对话的"问题改写" ----------
CONDENSE_PROMPT = """请根据下面的聊天记录，把用户最新的一句话改写成一个【不依赖上下文、能独立看懂】的完整问题。
只输出改写后的问题本身，不要解释，不要加引号。如果最新这句话本身已经完整，就原样返回。

聊天记录：
{history}

用户最新的话：{question}
"""


def condense_question(question: str, history: List[Dict[str, str]]) -> str:
    """多轮对话里，把"那它呢？"这种指代补全成完整问题，再去检索。

    为什么需要这一步？
      用户问「什么是梯度下降」→ 系统答了。
      用户接着问「那它的学习率呢？」——直接拿这句去检索，向量库里全是"它"，什么也搜不到。
      先改写成「梯度下降的学习率是什么」，检索才有意义。
    """
    if not history:
        return question

    recent = history[-6:]      # 只带最近 6 条，太长反而干扰
    lines = [f"{m['role']}：{m['content']}" for m in recent]
    prompt = CONDENSE_PROMPT.format(history="\n".join(lines), question=question)
    try:
        rewritten = chat_once([{"role": "user", "content": prompt}]).strip()
        return rewritten or question
    except Exception:
        return question        # 改写失败就退回原问题，不要让整个问答挂掉
