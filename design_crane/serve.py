"""RAGBot 本地服务：静态前端 + 问答 / 检索 / 入库 API。

为什么把 API 放在这里：
    前端是纯静态页面（design_crane），原来的 serve.py 只发文件。
    要让它问出真答案，就得有一个同源的本地接口，否则浏览器要么跨域、要么只能看演示。

边界：
    * 只监听 127.0.0.1，不对外；
    * 问答走 ragbot.flow.answer，检索走 retrievers，入库走 ingest + incremental；
    * 问答并发执行（有上限，见 ASK_SLOTS）；建库、上传这类写操作仍串行。
"""
import argparse
import base64
import json
import math
import queue
import os
import re
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta
from urllib.parse import parse_qs, unquote, urlparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

INBOX = ROOT / "data" / "inbox"
KBS_DIR = ROOT / "data" / "kbs"
FEEDBACK_DIR = ROOT / "data" / "feedback"
TRUST_FILE = ROOT / "data" / "trust" / "trust.json"
EXAM_DIR = ROOT / "data" / "exam"
MAX_UPLOAD = 25 * 1024 * 1024

_LOCK = threading.Lock()
# 问答不再走全局锁（两个人同时问应该并行）。改成有上限的并发槽：
# 槽位满了不是无限排队，而是明确回 429——排队只会把等待藏起来。
ASK_SLOTS = threading.BoundedSemaphore(max(1, int(os.environ.get("RAGBOT_MAX_CONCURRENCY", "4") or 4)))
ASK_WAIT_SECONDS = float(os.environ.get("RAGBOT_ASK_WAIT", "20") or 20)
_ENV_READY = False


def _load_env():
    global _ENV_READY
    if _ENV_READY:
        return
    try:
        from dotenv import load_dotenv

        for path in (ROOT / "llm-universe/.env", ROOT / ".env"):
            if path.exists():
                load_dotenv(path, override=True)
                break
    except ImportError:
        pass
    _ENV_READY = True


def _kb_allowed(meta, user, write: bool = False) -> bool:
    """管理员全可见；公共库所有人可读；私有库只有 owner 可读写。"""
    if user is None:
        return False
    if getattr(user, "is_admin", False):
        return True
    if write:
        return bool(meta.owner) and meta.owner == user.id
    return bool(meta.shared) or (bool(meta.owner) and meta.owner == user.id)


def _kb_for(kb_id: str, user, write: bool = False):
    from ragbot.kb import find_kb

    meta = find_kb(kb_id)
    if meta is None or not _kb_allowed(meta, user, write=write):
        return None
    return meta


def _require_kb(kb_id: str, user, write: bool = False):
    meta = _kb_for(kb_id, user, write=write)
    if meta is None:
        raise PermissionError("无权访问这个知识库")
    return meta


def _kbs(user=None):
    _load_env()
    from ragbot.kb import discover_kbs

    out = []
    for meta in discover_kbs():
        if user is not None and not _kb_allowed(meta, user):
            continue
        out.append({
            "kb_id": meta.kb_id,
            "name": meta.display_name or meta.kb_id,
            "profile": meta.profile or "",
            "chunks": meta.chunk_count or 0,
            "description": meta.description or "",
            "owner": meta.owner or "",
            "shared": bool(meta.shared),
            "mine": bool(user is not None and meta.owner == user.id),
        })
    return sorted(out, key=lambda row: row["kb_id"])


def _kb_display(kb_id):
    """库 id → 给人看的库名；认不出来就原样返回，不编名字。"""
    if not kb_id:
        return ""
    try:
        from ragbot.kb import find_kb

        meta = find_kb(kb_id)
        return (meta.display_name or meta.kb_id) if meta else kb_id
    except Exception:                                            # noqa: BLE001
        return kb_id


def _evidence_items(kb_id, evidence):
    """证据 → 前端条目（T4：多库时按每条自带的 kb_id 分别做引用定位）。"""
    rows_by_kb: dict[str, list] = {}
    for entry in evidence:
        if isinstance(entry, dict):
            rows_by_kb.setdefault(str(entry.get("kb_id") or kb_id or ""), []).append(entry)
    locations = {}
    for kb, rows in rows_by_kb.items():
        located = {}
        ids = [entry.get("id") for entry in rows if entry.get("id")]
        if kb and ids:
            try:
                from ragbot.citation import locate_many

                located = locate_many(kb, ids) or {}
            except Exception:                                    # noqa: BLE001
                located = {}
        locations[kb] = located
    items = []
    # Keep the original retrieval order: inline citation numbers refer to it.
    for entry in evidence:
        if not isinstance(entry, dict):
            continue
        kb = str(entry.get("kb_id") or kb_id or "")
        cid = str(entry.get("id") or "")
        loc = locations[kb].get(cid) or {}
        text = entry.get("text") or loc.get("text") or ""
        items.append({
            "id": cid,
            "file": loc.get("source_file") or entry.get("source_file") or entry.get("source") or "",
            "section": loc.get("section") or "",
            "text": text[:600],
            "char_start": loc.get("char_start"),
            "char_end": loc.get("char_end"),
            "source_url": loc.get("source_url") or "",
            "kb_id": kb,
            "kb_name": _kb_display(kb),
        })
    return items


_REFUSAL_MARKS = ("无法回答", "资料中没有", "资料未提及", "未提及", "没有找到")


def _is_refusal(text):
    """和 flow._verify 同一套拒答标记：前端据此决定要不要给「用常识解释」按钮。"""
    return any(mark in (text or "") for mark in _REFUSAL_MARKS)


def _user_api_key(user) -> str:
    """返回当前用户自己的 Key。

    默认策略：服务器 .env 的 Key 只给管理员（owner）用；普通账号必须填自己的 Key，
    免得测试号把 owner 的额度烧掉。需要临时放开时设 RAGBOT_ALLOW_SERVER_KEY_FOR_ALL=1。
    """
    if user is None:
        return ""
    try:
        from ragbot import accounts
        key = accounts.get_llm_settings(user.id).get("api_key", "") or ""
    except Exception:                                        # noqa: BLE001
        key = ""
    if key:
        return key
    if getattr(user, "is_admin", False):
        return ""
    if os.environ.get("RAGBOT_ALLOW_SERVER_KEY_FOR_ALL") == "1":
        return ""
    raise PermissionError("请先在「设置 → API 接入」填写你自己的智谱 API Key")


# ---------------------------------------------------------------------------
# 网页端会话记忆（2026-12-10）
#   只保留上一轮的「地区 / 年度 / 事项」三个槽位，用来接"那广东呢"这种省略追问；
#   **不保存历史答案**，下一轮仍然只依据本轮检索到的证据，避免错误跨轮传播。
#   键是（用户 id, 前端会话 id）：换用户、换会话都不会串。2 小时不用就丢，
#   进程重启也丢——网页里的对话记录不受影响，丢的只是这一层继承。
# ---------------------------------------------------------------------------
_SESSIONS: dict = {}
_SESSION_LOCK = threading.Lock()
_SESSION_TTL = 2 * 60 * 60
_SESSION_MAX = 1000


def _session_for(user, payload):
    """按（用户, 会话 id）取一个 SessionState 和它自己的锁。"""
    session_id = str(payload.get("session_id") or "").strip()[:80]
    if not session_id:
        return None, None
    key = (getattr(user, "id", "") or "", session_id)
    now = time.time()
    with _SESSION_LOCK:
        entry = _SESSIONS.get(key)
        if entry is None or now - entry["seen"] > _SESSION_TTL:
            from ragbot.session import SessionState

            entry = {"state": SessionState(), "seen": now, "lock": threading.Lock()}
            _SESSIONS[key] = entry
            if len(_SESSIONS) > _SESSION_MAX:
                stale = sorted(_SESSIONS.items(), key=lambda item: item[1]["seen"])
                for old_key, _ in stale[: max(1, _SESSION_MAX // 5)]:
                    if old_key != key:
                        _SESSIONS.pop(old_key, None)
        entry["seen"] = now
        return entry["state"], entry["lock"]


def _ask(payload, user=None):
    _load_env()
    from ragbot.flow import answer

    question = (payload.get("question") or "").strip()
    if not question:
        raise ValueError("问题不能为空")
    kb_id = payload.get("kb_id") or None
    kb_ids = payload.get("kb_ids")
    if isinstance(kb_ids, list):
        kb_ids = [str(item).strip() for item in kb_ids if str(item).strip()][:8]
        kb_ids = kb_ids or None
    else:
        kb_ids = None
    style = str(payload.get("style") or "").strip().lower()
    if style and style not in {"brief", "detailed", "cited"}:
        raise ValueError("style 只能是 brief / detailed / cited")
    model = _requested_model(payload)
    if payload.get("auto_task", True) is not False:
        from ragbot.task_detect import detect

        decision = detect(question)
        if decision["is_task"]:
            result = _task(payload, user)
            result["auto_task"] = True
            result["task_reason"] = decision["reason"]
            return result
    started = time.perf_counter()
    # 身份从这里传下去：flow 的缓存和日志都按 user_id 分区（flow.py:356 / 427）
    from design_crane.stage_events import active, observe
    from design_crane.citation_format import numbered_writer
    progress_options = {}
    if active():
        from ragbot.flow import build_default_handlers
        progress_options["handlers"] = observe(numbered_writer(build_default_handlers(kb_id, kb_ids, style=style), payload.get("suggestion_preferences")))
        progress_options['web_presentation'] = True
    from ragbot.llm import use_model
    from ragbot.credentials import use_api_key

    # 会话记忆：只把槽位传下去，历史答案不进上下文（见 _session_for 的说明）
    session, session_lock = _session_for(user, payload)

    def _run_answer():
        return answer(question, kb_id=kb_id, kb_ids=kb_ids, style=style,
                      user_id=user.id if user else "", session=session, **progress_options)

    with use_api_key(_user_api_key(user)), use_model(model):
        if session_lock is not None:
            with session_lock:
                result = _run_answer()
        else:
            result = _run_answer()
    elapsed = (time.perf_counter() - started) * 1000
    evidence = result.get("evidence") or []
    confidence = result.get("confidence") or {}
    if not confidence:
        # 命中缓存的回答走 _replay，缓存里没存 confidence；这里补算一次（纯函数，不调模型）
        try:
            from ragbot.confidence import assess

            confidence = assess(result)
        except Exception:                                        # noqa: BLE001
            confidence = {}
    answer_text = result.get("answer") or ""
    refused = _is_refusal(answer_text)
    common_sense = False
    notice = ""
    # 资料里没有答案时，直接把一般解释作为回答，并在界面上用一行小字声明来源。
    # 用户不需要再点「用常识解释」；拒绝回答对体验没有帮助（2026-12-08）。
    if refused and not result.get("table") and not result.get("tables"):
        try:
            from ragbot.llm import use_model
            from ragbot.credentials import use_api_key
            with use_api_key(_user_api_key(user)), use_model(model):
                extra = _explain({"question": question}, user)
            text = (extra.get("answer") or "").strip()
        except Exception:                                        # noqa: BLE001
            text = ""
        if text:
            answer_text = text
            refused = False
            common_sense = True
            notice = "以下内容不来自所选资料，仅为一般性解释，请自行核对。"
            evidence = []
            confidence = {}
    return {
        "ok": True,
        "question": question,
        "kb_id": result.get("kb_id") or kb_id or "",
        "kb_ids": result.get("kb_ids") or ([kb_id] if kb_id else []),
        "style": style,
        "answer": answer_text,
        "clarify": result.get("clarify_question") or "",
        "refused": refused,
        "grounded": not common_sense,
        "common_sense": common_sense,
        "notice": notice,
        "tier": result.get("tier") or "",
        "reason": result.get("reason") or "",
        "confidence": confidence,
        "elapsed_ms": round(elapsed),
        "cache_hit": bool(result.get("cache_hit")),
        "turn_id": result.get("turn_id") or "",
        "evidence_n": len(evidence),
        "evidence": _evidence_items(kb_id or (kb_ids[0] if kb_ids and len(kb_ids)==1 else None), evidence),
        "table": result.get("table") or None,
        "tables": result.get("tables") or None,
        "filters_relaxed": bool(result.get("filters_relaxed")),
        "trace": [step.get("step") for step in (result.get("trace") or [])
                  if isinstance(step, dict)],
    }


# ---------------------------------------------------------------------------
# T5 超范围解释通道
#   拒答之后，用常识解释一下。这份输出**不是资料答案**：
#   不进证据、不出引用、不计置信度、不进统计；前端固定加灰底与声明。
# ---------------------------------------------------------------------------
_EXPLAIN_SYSTEM = """你是知识解释助手。用户所问的内容在资料库中没有答案；请用可靠的一般知识解释概念、公式或背景，并守规矩：
1. 这是资料之外的一般性解释，不要声称来自资料；不要给文件名、网页链接、条款号或引用格式。
2. 公式用 LaTeX：行内 $...$，独立公式 $$...$$；分式写成 \frac{分子}{分母}。
3. 不确定的地方直接说不确定，不要编造细节。
4. 控制在 300 字以内，直接回答问题，不要写“常识补充”“非资料内容”这类自我说明。
"""


def _strip_citations(text):
    """后端也守一道：模型即使写了出处/链接，也不能带到用户面前。"""
    cleaned = re.sub(r"【[^】]{0,80}】", "", text or "")
    cleaned = re.sub(r"《[^》]{1,60}》", "", cleaned)
    cleaned = re.sub(r"https?://\S+", "", cleaned)
    cleaned = re.sub(r"[ \t]+\n", "\n", cleaned)
    return cleaned.strip()


def _explain(payload, user=None):
    _load_env()
    question = (payload.get("question") or "").strip()
    if not question:
        raise ValueError("问题不能为空")
    if len(question) > 2000:
        raise ValueError("问题请控制在 2000 字以内")
    _user_api_key(user)
    from ragbot.llm import chat_once, chat_stream, token_sink

    messages = [
        {"role": "system", "content": _EXPLAIN_SYSTEM},
        {"role": "user", "content": "请解释：" + question},
    ]
    sink = token_sink()
    if sink:
        pieces = []
        for piece in chat_stream(messages):
            pieces.append(piece)
            sink(piece)
        text = "".join(pieces)
    else:
        text = chat_once(messages)
    return {"ok": True, "answer": _strip_citations(text), "label": "一般解释"}


_TRANSLATION_CACHE: dict = {}


_TRANSLATE_SYSTEM = """你是学术与技术文档翻译助手。把用户提供的文本翻译成简体中文：
1. 忠实原意，不增删事实；保留数字、单位、公式（LaTeX 原样保留）。
2. 专业术语首次出现时可用「中文（English）」形式；不要加解释性前言或总结。
3. 保留原有的段落和列表结构。
"""


def _translate(payload, user=None):
    _load_env()
    text = str(payload.get("text") or "").strip()
    if not text:
        raise ValueError("没有可翻译的文本")
    if len(text) > 5000:
        text = text[:5000]
    target = "简体中文" if str(payload.get("target") or "zh") != "en" else "English"
    _user_api_key(user)
    from ragbot import accounts
    from ragbot.credentials import use_api_key
    from ragbot.llm import chat_once, chat_stream, token_sink, use_model
    stored = accounts.get_llm_settings(user.id) if user else {"api_key": "", "chat_model": ""}
    cache_key = (getattr(user, "id", ""), text, target, stored.get("chat_model", ""))
    if cache_key in _TRANSLATION_CACHE:
        return {"ok": True, "text": _TRANSLATION_CACHE[cache_key]}
    messages = [
        {"role": "system", "content": _TRANSLATE_SYSTEM},
        {"role": "user", "content": "翻译成" + target + "：" + chr(10) + text},
    ]
    sink = token_sink()
    with use_api_key(stored.get("api_key", "")), use_model(stored.get("chat_model") or "glm-4-flash"):
        if sink:
            pieces = []
            for piece in chat_stream(messages):
                pieces.append(piece)
                sink(piece)
            out = "".join(pieces)
        else:
            out = chat_once(messages, retries=1)
    result = (out or "").strip()
    if result:
        if len(_TRANSLATION_CACHE) > 200:
            _TRANSLATION_CACHE.clear()
        _TRANSLATION_CACHE[cache_key] = result
    return {"ok": True, "text": result}


_MINDMAP_SYSTEM = """你是知识架构师。根据资料片段，为这个知识库生成一张概念思维导图。
要求：
1. 只输出 JSON，不要 Markdown 代码围栏，不要解释。
2. 结构：{"title":"根主题","summary":"一句话","children":[{"title":"...","summary":"...","children":[...]}]}
3. 3–4 层，25–40 个节点；第一层 3–6 个核心主题，每个主题下 3–6 个子概念；不要「研究背景」「相关内容」这种泛词。
4. 标题不超过 14 个字；英文概念写中文名（可括号附原词）。
5. summary 用一句话说明这个节点在资料里讲什么。
6. 按分类、因果或流程组织，不要按文件/章节平铺。
"""


def _mindmap_cache_path(kb_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in kb_id)[:80]
    target = ROOT / "data" / "mindmaps"
    target.mkdir(parents=True, exist_ok=True)
    return target / (safe + ".json")


def _mindmap(kb_id: str, refresh: bool = False, model: str = "", user=None):
    import json as _json
    from ragbot.kb import find_kb
    from ragbot.store import get_all_docs_for

    meta = find_kb(kb_id)
    if meta is None:
        raise ValueError(f"找不到知识库 {kb_id}")
    cache = _mindmap_cache_path(kb_id)
    corpus = meta.corpus_sha256 or ""
    if not refresh and cache.exists():
        try:
            saved = _json.loads(cache.read_text(encoding="utf-8"))
            if (not corpus or saved.get("corpus_sha256") == corpus) and saved.get("version") == 2:
                return {"ok": True, "kb_id": kb_id, "cached": True, **saved}
        except Exception:                                    # noqa: BLE001
            pass
    _user_api_key(user)
    docs = get_all_docs_for(kb_id)
    if not docs:
        raise ValueError("这个知识库还没有可用的文本片段")
    if len(docs) > 140:
        step = max(1, len(docs) // 140)
        docs = docs[::step][:140]
    NL = chr(10)
    blocks = []
    for i, doc in enumerate(docs, 1):
        section = getattr(doc, "section", "") or ""
        text = (getattr(doc, "text", "") or "")[:260]
        blocks.append(f"[{i}] {section}" + NL + text)
    prompt = "知识库：" + (meta.display_name or kb_id) + NL + NL + "资料片段：" + NL + (NL + NL).join(blocks)
    from ragbot import accounts
    from ragbot.credentials import use_api_key
    from ragbot.llm import chat_once, use_model
    _user_api_key(user)
    stored = accounts.get_llm_settings(user.id) if user else {"api_key": "", "chat_model": ""}
    chosen = model or stored.get("chat_model") or "glm-4-flash"
    with use_api_key(stored.get("api_key", "")), use_model(chosen):
        raw = chat_once([
            {"role": "system", "content": _MINDMAP_SYSTEM},
            {"role": "user", "content": prompt},
        ], retries=1)
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("模型没有返回 JSON 结构的思维导图")
    data = _json.loads(text[start:end + 1])

    def clean(node, depth=0):
        if not isinstance(node, dict) or depth > 4:
            return None
        title = str(node.get("title") or "").strip()[:24]
        if not title:
            return None
        children = []
        for child in (node.get("children") or [])[:8]:
            item = clean(child, depth + 1)
            if item:
                children.append(item)
        return {"title": title, "summary": str(node.get("summary") or "").strip()[:160],
                "children": children}

    tree = clean(data)
    if not tree:
        raise ValueError("思维导图结构为空")
    count = 0
    def limit(node):
        nonlocal count
        if count >= 45:
            return False
        count += 1
        node["children"] = [c for c in node.get("children", []) if limit(c)]
        return True
    limit(tree)
    payload = {"version": 2, "kb_id": kb_id, "kb_name": meta.display_name or kb_id,
               "corpus_sha256": corpus, "generated_at": time.time(), "tree": tree}
    cache.write_text(_json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "cached": False, **payload}


def _task(payload, user=None):
    """任务模式（A2）：显式调用多步循环，预算受限。

    和 `/api/ask` 的区别：这里跑的是 propose → validate → act → observe 的循环，
    一定会停（目标达成 / 无进展 / 预算 / 危险步 / 安全停），返回逐步 trace。
    默认不打开；前端必须由用户显式勾「任务模式」才会走到这里。
    """
    _load_env()
    from ragbot.agent_loop import AgentLoop
    from ragbot.budget import Budget
    from ragbot.flow import build_default_handlers
    from ragbot.intent import parse_rules
    from ragbot.pipeline import _evidence_dict
    from ragbot.planner import LLMPlanner, RulePlanner

    question = (payload.get("question") or "").strip()
    if not question:
        raise ValueError("问题不能为空")
    if len(question) > 2000:
        raise ValueError("问题请控制在 2000 字以内")
    kb_id = payload.get("kb_id") or None
    kb_ids = payload.get("kb_ids")
    if isinstance(kb_ids, list):
        kb_ids = [str(item).strip() for item in kb_ids if str(item).strip()][:8] or None
    else:
        kb_ids = None
    style = str(payload.get("style") or "").strip().lower()
    if style and style not in {"brief", "detailed", "cited"}:
        raise ValueError("style 只能是 brief / detailed / cited")
    try:
        max_steps = int(payload.get("max_steps") or 8)
    except (TypeError, ValueError):
        max_steps = 8
    max_steps = max(3, min(10, max_steps))
    planner_name = str(payload.get("planner") or "rule").strip().lower()
    planner = (LLMPlanner(max_steps=max_steps) if planner_name == "llm"
               else RulePlanner())

    started = time.perf_counter()
    from design_crane.stage_events import observe
    from design_crane.citation_format import numbered_writer
    handlers = observe(numbered_writer(build_default_handlers(kb_id, kb_ids, style=style), payload.get("suggestion_preferences")))
    slots = parse_rules(question).slots
    from ragbot.llm import use_model

    from ragbot.credentials import use_api_key

    with use_api_key(_user_api_key(user)), use_model(_requested_model(payload)):
        state = AgentLoop(
            planner, handlers,
            budget=Budget(max_steps=max_steps, max_calls=max_steps),
        ).run(question, slots)
    elapsed = (time.perf_counter() - started) * 1000
    evidence = [item if isinstance(item, dict) else _evidence_dict(item)
                for item in (state.evidence or [])]
    answer_text = state.answer or ""
    if not answer_text and getattr(slots, "needs_clarify", False):
        # 槽位不足时规则计划是空的（门禁会拒），这时该给用户一句澄清问法而不是空白
        answer_text = slots.clarify_question or "请补充要查询的地区、年度和具体事项。"
    return {
        "ok": True,
        "mode": "task",
        "question": question,
        "kb_id": kb_id or "",
        "kb_ids": kb_ids or ([kb_id] if kb_id else []),
        "style": style,
        "answer": answer_text,
        "refused": _is_refusal(answer_text),
        "stop_reason": state.stop_reason,
        "stop_detail": state.stop_detail,
        "needs_human": bool(state.needs_human),
        "steps": state.trace,
        "steps_done": state.steps_done,
        "budget": state.budget.as_dict() if hasattr(state.budget, "as_dict") else {},
        "evidence_n": len(evidence),
        "evidence": _evidence_items(kb_id or (kb_ids[0] if kb_ids and len(kb_ids)==1 else None), evidence),
        "elapsed_ms": round(elapsed),
    }


def _search(payload, user=None):
    _load_env()
    from ragbot import retrievers

    query = (payload.get("query") or "").strip()
    if not query:
        raise ValueError("检索词不能为空")
    kb_id = payload.get("kb_id") or None
    if kb_id:
        _require_kb(kb_id, user)
    k = max(1, min(30, int(payload.get("k") or 8)))
    from ragbot.credentials import use_api_key
    with use_api_key(_user_api_key(user)):
        hits = (retrievers.search_hybrid_for(kb_id, query, k=k) if kb_id
                else retrievers.search_hybrid(query, k=k))
    out = []
    for doc in hits:
        out.append({
            "id": getattr(doc, "id", ""),
            "file": getattr(doc, "source", ""),
            "text": (getattr(doc, "text", "") or "")[:400],
            "region": getattr(doc, "region", ""),
            "year": getattr(doc, "year", 0),
        })
    return {"ok": True, "query": query, "hits": out}


def _safe_id(name: str) -> str:
    import re

    stem = Path(name).stem.lower()
    slug = re.sub(r"[^a-z0-9]+", "_", stem).strip("_")
    return (slug or "kb")[:40]


def _run_new_kb(path: Path, kb_id: str, display: str, profile: str = "", api_key: str = "", owner: str = "", shared: bool = False):
    from ragbot.embeddings import ZhipuEmbeddings
    from ragbot.ingest import build_from_plan, plan_ingest

    classifier = None
    if profile and profile != "auto":
        # 用户手动指定类型时以用户为准：自动识别不出来（unknown）不该挡路。
        # 必须通过 classifier 传进去——plan 建好后再改字段会让它的摘要失效，建库会被拒。
        from ragbot.doc_type import DocTypeResult

        def classifier(source, text, _profile=profile):
            return DocTypeResult(type=_profile, confidence=1.0,
                                 signals={"manual": True}, reasons=["用户在上传时指定"])

    from ragbot.credentials import use_api_key

    with use_api_key(api_key):
        plan = plan_ingest(path, classifier=classifier)
        if getattr(plan, "blocked", False):
            raise RuntimeError(getattr(plan, "block_reason", "") or "解析失败")
        out_dir = KBS_DIR / kb_id
        meta = build_from_plan(plan, out_dir, kb_id=kb_id, embedder=ZhipuEmbeddings())
    keep = out_dir / "_source"
    keep.mkdir(parents=True, exist_ok=True)
    try:
        (keep / path.name).write_bytes(path.read_bytes())
    except OSError:
        pass
    from ragbot import registry

    registry.add({
        "kb_id": kb_id,
        "dir": str(out_dir.relative_to(ROOT)).replace("\\", "/"),
        "profile": getattr(plan, "profile_id", "") or "",
        "description": f"上传文档：{path.name} · {meta.get('chunk_count', 0)} 块",
        "display_name": display,
        "owner": owner,
        "shared": bool(shared),
    })
    return {"kb_id": kb_id, "chunk_count": meta.get("chunk_count", 0)}


def _run_append(kb_id: str, path: Path, api_key: str = ""):
    from ragbot.embeddings import ZhipuEmbeddings
    from ragbot.incremental import append_file
    from ragbot.kb import find_kb

    meta = find_kb(kb_id)
    if meta is None:
        raise RuntimeError(f"找不到知识库 {kb_id}")
    from ragbot.credentials import use_api_key

    with use_api_key(api_key):
        result = append_file(Path(meta.path), path, embedder=ZhipuEmbeddings())
    return {"kb_id": kb_id, "added": result.get("added", 0) if isinstance(result, dict) else 0}


def _upload(payload, user=None):
    # 权限判定在 Handler 层（只有管理员），这里只保证接口签名一致
    _load_env()
    name = Path(str(payload.get("name") or "upload.txt")).name
    if Path(name).suffix.lower() not in {".txt", ".md", ".csv", ".pdf", ".docx"}:
        raise ValueError("只支持 .txt / .md / .csv / .pdf / .docx；.doc 请先转换")
    raw = base64.b64decode(payload.get("content") or "")
    if not raw:
        raise ValueError("文件内容为空")
    if len(raw) > MAX_UPLOAD:
        raise ValueError("文件超过 25MB")
    folder = INBOX / time.strftime("%Y%m%d-%H%M%S")
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / name
    target.write_bytes(raw)

    mode = payload.get("mode") or "new"
    from ragbot import jobs

    ok, used, limit = _accounts().consume(user.id, "uploads")
    if not ok:
        raise PermissionError(f"今日上传额度已用完（{used}/{limit}）")
    if mode == "append":
        kb_id = str(payload.get("kb_id") or "")
        if not kb_id:
            raise ValueError("追加模式需要指定知识库")
        _require_kb(kb_id, user, write=True)
        job_id = jobs.start(f"append:{kb_id}", _run_append, kb_id, target, _user_api_key(user))
    else:
        display = str(payload.get("kb_name") or Path(name).stem)[:40]
        kb_id = _safe_id(name)
        base_id, index = kb_id, 2
        from ragbot.kb import find_kb

        while find_kb(kb_id) is not None:
            kb_id = f"{base_id}_{index}"
            index += 1
        profile = str(payload.get("profile") or "auto")
        shared = bool(payload.get("shared")) and bool(getattr(user, "is_admin", False))
        job_id = jobs.start(f"build:{kb_id}", _run_new_kb, target, kb_id, display, profile, _user_api_key(user), user.id, shared)
    return {"ok": True, "job_id": job_id, "mode": mode, "name": name}


def _sources(kb_id: str, user=None):
    _load_env()
    from ragbot.incremental import list_sources
    from ragbot.kb import find_kb

    meta = find_kb(kb_id)
    if meta is None:
        raise ValueError(f"找不到知识库 {kb_id}")
    raw = list_sources(Path(meta.path)) or {}
    rows = []
    for name, entry in raw.items():
        entry = entry if isinstance(entry, dict) else {}
        rows.append({"name": name,
                     "index": entry.get("file_index", ""),
                     "sha": str(entry.get("sha256", ""))[:10],
                     "added_at": entry.get("added_at", "")})
    return {"ok": True, "kb_id": kb_id, "sources": rows}


def _feedback_post(payload, user=None):
    """把一条 👍 / 👎 落成文件。

    为什么不在浏览器里存：反馈只有落到盘上才算数据，才能进标注、进评测集；
    存 localStorage 里换台机器就没了。
    写入用追加（每行一条 JSON），不覆盖历史；文件按月分，便于直接当数据集读。
    """
    _load_env()
    verdict = str(payload.get("verdict") or "").strip()
    if verdict not in {"up", "down", "none"}:
        raise ValueError("verdict 只能是 up / down / none")
    question = str(payload.get("question") or "").strip()
    if not question:
        raise ValueError("问题不能为空")
    FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)
    stamp = time.time()
    row = {
        "id": f"fb-{int(stamp * 1000)}-{os.getpid():d}",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(stamp)),
        "verdict": verdict,
        "reason": str(payload.get("reason") or "")[:200],
        "comment": str(payload.get("comment") or "")[:2000],
        "question": question[:500],
        "answer": str(payload.get("answer") or "")[:4000],
        "kb_id": str(payload.get("kb_id") or ""),
        "turn_id": str(payload.get("turn_id") or ""),
        "session_id": str(payload.get("session_id") or ""),
        "local_turn": str(payload.get("local_turn") or ""),
        "evidence_files": [str(x)[:200] for x in (payload.get("evidence_files") or [])][:10],
        "user": (user.email if user else "") or os.environ.get("RAGBOT_USER") or "local",
    }
    path = FEEDBACK_DIR / f"feedback_{time.strftime('%Y%m')}.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    try:
        saved = str(path.relative_to(ROOT)).replace("\\", "/")
    except ValueError:                         # 目录被换到别处（测试或自定义路径）
        saved = str(path)
    return {"ok": True, "id": row["id"], "saved": saved}


def _feedback_recent(limit=200):
    """按时间倒序返回最近的反馈，供「问答记录」页汇总。"""
    if not FEEDBACK_DIR.exists():
        return {"ok": True, "total": 0, "items": []}
    rows = []
    for path in sorted(FEEDBACK_DIR.glob("feedback_*.jsonl")):
        try:
            with path.open(encoding="utf-8") as handle:
                for line in handle:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        rows.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            continue
    rows.sort(key=lambda row: row.get("at", ""))
    return {"ok": True, "total": len(rows), "items": rows[-limit:][::-1]}


def _trust():
    """成绩单/信任页的数据源，与 `汇报材料/1127/03_验收与口径/数字快照_1124.md` 对齐。"""
    if not TRUST_FILE.exists():
        raise ValueError("缺少 data/trust/trust.json")
    with TRUST_FILE.open(encoding="utf-8") as handle:
        return json.load(handle)


def _exam_structure():
    """卷面结构：由 scripts/build_exam_pages.py 从官方大纲抽出。"""
    path = EXAM_DIR / "exam_structure.json"
    if not path.exists():
        raise ValueError("缺少 data/exam/exam_structure.json，先跑 scripts/build_exam_pages.py")
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _exam_examples(params):
    """官方例题：整个文件不大（一百多条），每次读一遍，按模块/关键词过滤后分页。"""
    path = EXAM_DIR / "examples.jsonl"
    if not path.exists():
        raise ValueError("缺少 data/exam/examples.jsonl，先跑 scripts/build_exam_pages.py")
    rows = []
    with path.open(encoding="utf-8") as handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    module = (params.get("module") or ["all"])[0]
    keyword = (params.get("q") or [""])[0].strip()
    try:
        offset = max(0, int((params.get("offset") or ["0"])[0]))
        limit = max(1, min(60, int((params.get("limit") or ["30"])[0])))
    except ValueError:
        offset, limit = 0, 30
    if module and module != "all":
        rows = [row for row in rows if row.get("module") == module]
    if keyword:
        rows = [row for row in rows
                if keyword in (row.get("question") or "") or keyword in (row.get("answer") or "")]
    counts = {}
    for row in rows:
        name = row.get("module") or "未标注"
        counts[name] = counts.get(name, 0) + 1
    page = rows[offset: offset + limit]
    return {"ok": True, "total": len(rows), "offset": offset, "items": page, "counts": counts}


# ---------------------------------------------------------------------------
# 账号与鉴权
#
# 身份只在这里解析一次，往下全部是「传 user」：answer(user_id=...)、反馈的 user 字段。
# 只有 /api/health 和登录注册是公开的，其余 /api/* 一律要 token。
# ---------------------------------------------------------------------------
PUBLIC_GET = {"/api/health"}
PUBLIC_POST = {"/api/auth/login", "/api/auth/register"}


def _accounts():
    _load_env()
    from ragbot import accounts

    return accounts


def _user_payload(user):
    return {"id": user.id, "email": user.email, "is_admin": user.is_admin,
            "quota": _accounts().peek(user.id)}


class TooManyAttempts(Exception):
    """登录被限次，回 429。"""


def _auth_login(payload, ip=""):
    acc = _accounts()
    email = str(payload.get("email") or "").strip().lower()
    keys = [f"email:{email}"] + ([f"ip:{ip}"] if ip else [])
    if not all(acc.login_allowed(key) for key in keys):
        raise TooManyAttempts(f"登录尝试太频繁，歇 {acc.LOGIN_BLOCK_SECONDS // 60} 分钟再试")
    try:
        token = acc.login(email, str(payload.get("password") or ""))
    except acc.AuthError:
        for key in keys:
            acc.note_login_failure(key)
        raise
    for key in keys:
        acc.clear_login_failures(key)
    return {"ok": True, "token": token, "user": _user_payload(acc.resolve(token))}


def _auth_register(payload, ip=""):
    acc = _accounts()
    invite = str(payload.get("invite") or "").strip()
    if invite:
        user, token = acc.register(invite, str(payload.get("email") or ""),
                                   str(payload.get("password") or ""))
    else:
        user, token = acc.register_open(str(payload.get("email") or ""),
                                        str(payload.get("password") or ""))
    return {"ok": True, "token": token, "user": _user_payload(user)}


def _admit(user):
    """额度与限流的闸门。返回 (状态码, 响应体) 表示拦下；None 表示放行。

    先查额度再查频率：额度用完的人不必再提示「歇一分钟」。
    """
    acc = _accounts()
    quota = acc.peek(user.id)["asks"]
    if quota["remaining"] is not None and quota["remaining"] <= 0:
        return 429, {"ok": False,
                     "error": f"今日额度已用完（{quota['limit']} 次/天），明天再来",
                     "quota": quota}
    if not acc.rate_ok(user.id):
        return 429, {"ok": False, "error": "问得太快了，歇一分钟再试", "rate_limited": True}
    return None


ALLOWED_MODELS = {"glm-4-flash", "glm-4-air"}


def _requested_model(payload) -> str:
    """设置里选的模型档位；不传或非法就回默认，不因一个坏字段让问答失败。"""
    model = str(payload.get("model") or "").strip().lower()
    return model if model in ALLOWED_MODELS else ""


ROUTES = {
    ("GET", "/api/health"): lambda payload: {"ok": True, "kbs": len(_kbs())},
    ("GET", "/api/kbs"): lambda payload: {"ok": True, "kbs": _kbs()},
    ("POST", "/api/ask"): _ask,
    ("POST", "/api/task"): _task,
    ("POST", "/api/explain"): _explain,
    ("POST", "/api/search"): _search,
    ("POST", "/api/upload"): _upload,
    ("POST", "/api/feedback"): _feedback_post,
}


# ---------------------------------------------------------------------------
# A4 问答轨迹（本地版 LangSmith）
#
# 数据源有两份，字段并不完全一样：
#   * data/logs/trace-YYYYMMDD.jsonl —— flow 每轮一条，有 turn_id / judged /
#     latency_ms / evidence_ids / confidence，但当前版本**没有写 steps 和 verdict**；
#   * data/traces/ragbot.jsonl —— 旧 tracing 格式，有 latency_ms 分项和 validation，
#     但没有 turn_id。
# 所以这里做三件事：按 turn_id 找 flow 日志；能在旧 trace 里对上就合并；
# 对不上的字段只做「用已有字段推断」，并在 warnings / note 里写明来源，
# 不为了页面好看补假数字。旧 trace 若没有 turn_id，只在问题唯一匹配时采用。
# ---------------------------------------------------------------------------
TRACE_FILE = Path(os.environ.get("RAGBOT_TRACE_FILE")
                  or (ROOT / "data" / "traces" / "ragbot.jsonl"))
LOG_DIR = Path(os.environ.get("RAGBOT_LOG_DIR") or (ROOT / "data" / "logs"))


def _log_error(path: str, exc: BaseException, *, user_id: str = "") -> None:
    """程序错误单独落一条（2026-11-30）：与正常拒答分开，便于复盘。

    日志写失败不能影响响应，所以整段吞异常；分类复用 ragbot.errors。
    """
    try:
        from ragbot.errors import explain

        info = explain(exc)
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        target = Path(LOG_DIR) / f"errors-{time.strftime('%Y%m%d')}.jsonl"
        row = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "path": path or "",
            "type": type(exc).__name__,
            "kind": info["kind"],
            "message": info["message"],
            "hint": info["hint"],
            "retry": info["retry"],
            "detail": info["detail"],
            "user_id": user_id or "",
        }
        with target.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + chr(10))
    except Exception:                                            # noqa: BLE001
        pass

TRACE_LAYERS = ("citation", "fact_unit", "refusal", "alignment")
_FALLBACK_STEPS = {
    "repair_decision", "rewrite", "regenerate", "re_generate", "retry",
    "verbatim_repair",
}


def _read_jsonl(path):
    """逐行读 JSONL；坏行跳过，文件不存在就空。轨迹坏了不能把接口带崩。"""
    path = Path(path)
    if not path.exists() or not path.is_file():
        return
    try:
        with path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except (ValueError, TypeError):
                    continue
                if isinstance(row, dict):
                    yield row
    except OSError:
        return


def _jsonl_paths(target):
    target = Path(target)
    if target.is_dir():
        return sorted(target.glob("*.jsonl"))
    return [target]


def _number(value):
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _round_ms(value):
    number = _number(value)
    return None if number is None else round(number, 1)


def _parse_ts(value):
    if not isinstance(value, str) or not value:
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None


def _epoch(value):
    moment = _parse_ts(value)
    return None if moment is None else moment.timestamp()


def _find_turn(turn_id, log_dir):
    """flow 日志按 turn_id 找；同 id 多条时取最后一条（后写覆盖先写）。"""
    found = None
    for path in sorted(Path(log_dir).glob("trace-*.jsonl")):
        for row in _read_jsonl(path):
            if str(row.get("turn_id") or "") == turn_id:
                found = (path, row)
    return found


def _find_trace(turn_id, trace_file, *, question="", turn_ts=""):
    """旧 trace 优先按 turn_id / trace_id 对；没有时只接受唯一问题匹配。"""
    by_id, by_question = [], []
    for path in _jsonl_paths(trace_file):
        for row in _read_jsonl(path):
            ids = {str(row.get("turn_id") or ""), str(row.get("trace_id") or ""),
                   str(row.get("id") or "")}
            if turn_id in ids:
                by_id.append((path, row))
            elif question and str(row.get("question") or "") == question:
                by_question.append((path, row))
    if by_id:
        return (*by_id[-1], "turn_id", "")
    if not by_question:
        return None
    if len(by_question) == 1:
        return (*by_question[0], "question", "旧 tracing 记录没有 turn_id，按问题唯一匹配")
    # 多条同问题时取时间和本轮最近的一条，并明确告诉调用方这是推断的关联
    wanted = _epoch(turn_ts)
    if wanted is None:
        return (*by_question[-1], "question-latest",
                "旧 tracing 记录没有 turn_id，多条同问题记录取最后一条")
    chosen = min(by_question,
                 key=lambda item: abs((_epoch(item[1].get("created_at")) or 0) - wanted))
    return (*chosen, "question-nearest",
            "旧 tracing 记录没有 turn_id，多条同问题记录按时间取最近一条")


def _is_fallback(step, raw):
    if raw.get("is_fallback") is True:
        return True
    if step in _FALLBACK_STEPS:
        return True
    if step == "generate" and (_number(raw.get("round")) or 0) > 0:
        return True
    if step == "generate" and (_number(raw.get("attempt")) or 1) > 1:
        return True
    return False


def _normalize_steps(raw_steps):
    steps = []
    for index, raw in enumerate(raw_steps or []):
        if not isinstance(raw, dict):
            continue
        step = str(raw.get("step") or f"step_{index + 1}")
        contract = {key: value for key, value in raw.items()
                    if key not in {"step", "agent", "ms", "ok", "is_fallback"}}
        steps.append({
            "step": step,
            "agent": str(raw.get("agent") or ""),
            "ms": _round_ms(raw.get("ms")),
            "ok": bool(raw.get("ok", True)),
            "is_fallback": _is_fallback(step, raw),
            "layer": str(raw.get("layer") or ""),
            "contract": contract,
            "note": str(raw.get("note") or ""),
            "inferred": False,
        })
    return steps


def _infer_steps(log, trace, *, answer, evidence_n, judged, total_ms, verdict):
    """日志没有 steps 时，只把确实记录过的字段摊成时间轴，不编分步耗时。"""
    if log.get("cache_hit"):
        return [{
            "step": "cache_replay", "agent": "缓存", "ms": _round_ms(total_ms),
            "ok": True, "is_fallback": False, "layer": "",
            "contract": {"cache_hit": True, "evidence_n": evidence_n,
                         "tier": log.get("tier") or log.get("route") or ""},
            "note": "缓存命中：整轮耗时可以直接量到，但没有检索/生成分步记录。",
            "inferred": True,
        }]

    latency = trace.get("latency_ms") if isinstance(trace, dict) else None
    latency = latency if isinstance(latency, dict) else {}
    validation = trace.get("validation") if isinstance(trace, dict) else None
    validation = validation if isinstance(validation, dict) else {}
    has_latency = any(latency.get(key) is not None for key in ("retrieval", "generation"))
    if has_latency:
        source_note = "旧 tracing 记录提供了分步耗时"
    elif validation:
        source_note = "旧 tracing 记录只有 validation 汇总，没有分步耗时"
    else:
        source_note = "flow 日志没有记录 steps；分步耗时未知，顺序按处理阶段还原"

    steps = [{
        "step": "retrieve", "agent": "检索官",
        "ms": _round_ms(latency.get("retrieval")),
        "ok": bool(evidence_n), "is_fallback": False, "layer": "",
        "contract": {"evidence_n": evidence_n,
                     "kb_id": log.get("kb_id") or "",
                     "filters_relaxed": bool(log.get("filters_relaxed"))},
        "note": source_note, "inferred": True,
    }, {
        "step": "generate", "agent": "写作官",
        "ms": _round_ms(latency.get("generation")),
        "ok": bool((answer or "").strip()), "is_fallback": False, "layer": "",
        "contract": {"answer_chars": len(answer or ""),
                     "tier": log.get("tier") or log.get("route") or ""},
        "note": source_note, "inferred": True,
    }, {
        "step": "verify", "agent": "审校官", "ms": None,
        "ok": judged == "pass", "is_fallback": False,
        "layer": str(verdict.get("layer") or ""),
        "contract": {"judged": judged,
                     "confidence": log.get("confidence") or "",
                     "validation": validation},
        "note": ("旧 tracing 记录只有 validation 汇总，没有审校耗时" if validation
                 else "flow 日志只记录 judged，没有失败层"),
        "inferred": True,
    }]
    return steps


def _verdict_from_validation(validation, *, answer, judged):
    validation = validation if isinstance(validation, dict) else {}
    ok = judged == "pass"
    if ok:
        return {"ok": True, "layer": "", "reasons": [], "metrics": validation}
    rejected = int(_number(validation.get("rejected_claims")) or 0)
    citation_bad = any(
        _number(validation.get(key)) is not None
        and (_number(validation.get(key)) or 0) < 1
        for key in ("citation_validity", "citation_correctness",
                    "citation_completeness")
    )
    json_bad = validation.get("json_parse_ok") == 0
    if citation_bad or rejected:
        layer = "citation"
    elif json_bad:
        layer = "alignment"
    elif not str(answer or "").strip() or validation.get("claim_count") == 0:
        layer = "refusal"
    else:
        layer = "fact_unit"
    reasons = []
    if layer == "citation":
        reasons.append(
            "引文校验未通过：validity={} correctness={} completeness={}，拒绝 {} 条".format(
                validation.get("citation_validity"),
                validation.get("citation_correctness"),
                validation.get("citation_completeness"),
                rejected,
            )
        )
    elif layer == "alignment":
        reasons.append("输出 JSON 解析未通过")
    elif layer == "refusal":
        reasons.append("答案为空或没有抽到可核验的主张")
    else:
        reasons.append("主张与证据单元未对齐")
    return {"ok": False, "layer": layer, "reasons": reasons, "metrics": validation}


def _derive_verdict(log, trace, *, answer, judged):
    for holder in (log, trace if isinstance(trace, dict) else {}):
        raw = holder.get("verdict") if isinstance(holder, dict) else None
        if isinstance(raw, dict):
            reasons = raw.get("reasons") or raw.get("reason") or []
            if isinstance(reasons, str):
                reasons = [reasons]
            metrics = raw.get("metrics")
            if not isinstance(metrics, dict):
                metrics = trace.get("validation") if isinstance(trace, dict) else {}
            return {
                "ok": bool(raw.get("ok", judged == "pass")),
                "layer": str(raw.get("layer") or ""),
                "reasons": [str(item) for item in reasons if str(item).strip()],
                "metrics": metrics if isinstance(metrics, dict) else {},
            }
    validation = trace.get("validation") if isinstance(trace, dict) else None
    if isinstance(validation, dict) and validation:
        return _verdict_from_validation(validation, answer=answer, judged=judged)
    if judged == "pass":
        return {"ok": True, "layer": "", "reasons": [], "metrics": {}}
    return {
        "ok": False, "layer": "",
        "reasons": ["日志只记录 judged=fail，没有记录失败层"],
        "metrics": {},
    }


def _usage_stats(log, total_ms, usage_file):
    """模型调用次数只能按 llm_usage.jsonl 的时间窗推，标明是推断。"""
    ts = log.get("ts") if isinstance(log, dict) else None
    end = _parse_ts(ts)
    if end is None:
        return None, None, "日志没有可解析的 ts，无法关联 llm_usage.jsonl"
    total = _number(total_ms)
    if total is None:
        return None, None, "日志没有本轮的 latency_ms，无法确定调用窗口"
    start = end - timedelta(milliseconds=max(total, 0)) - timedelta(seconds=2)
    stop = end + timedelta(seconds=2)
    if not Path(usage_file).exists():
        return None, None, "没有 llm_usage.jsonl 调用台账"
    calls = 0
    prompt = 0
    completion = 0
    for row in _read_jsonl(usage_file):
        moment = _parse_ts(row.get("ts"))
        if moment is None or not (start <= moment <= stop):
            continue
        calls += 1
        prompt += int(_number(row.get("prompt_tokens")) or 0)
        completion += int(_number(row.get("completion_tokens")) or 0)
    note = ("按 llm_usage.jsonl 的时间窗推断，可能包含并发问答的调用；"
            "不是按 turn_id 精确归属")
    if calls == 0:
        note = "时间窗内没有模型调用记录（缓存命中或澄清问题可能不调模型）"
    return calls, {"prompt": prompt, "completion": completion,
                   "total": prompt + completion}, note


def _trace_tree(turn_id, *, trace_file=None, log_dir=None, usage_file=None):
    """把一个 turn_id 拼成一棵树；找不到返回 None。

    纯函数：所有数据路径都能显式传入，测试用 tmp_path 就能离线跑。
    """
    tid = str(turn_id or "").strip()
    if not tid:
        return None
    log_dir = Path(log_dir) if log_dir is not None else LOG_DIR
    trace_file = Path(trace_file) if trace_file is not None else TRACE_FILE
    found_log = _find_turn(tid, log_dir)
    log_path, log = found_log if found_log else (None, {})
    question = str(log.get("query") or "") if log else ""
    found_trace = _find_trace(tid, trace_file, question=question,
                              turn_ts=log.get("ts") if log else "")
    if found_trace:
        trace_path, trace, matched_by, trace_warning = found_trace
    else:
        trace_path, trace, matched_by, trace_warning = None, {}, "", ""
    if not log and not trace:
        return None

    trace = trace if isinstance(trace, dict) else {}
    answer = str(log.get("answer") or trace.get("answer") or "")
    evidence_ids = log.get("evidence_ids")
    if not isinstance(evidence_ids, list):
        evidence_ids = []
    trace_ids = trace.get("final_context_ids")
    if not evidence_ids and isinstance(trace_ids, list):
        evidence_ids = trace_ids
    evidence_ids = [str(item) for item in evidence_ids if str(item).strip()]
    evidence_n = int(_number(log.get("evidence_n")) or len(evidence_ids))
    judged = log.get("judged")
    if judged not in ("pass", "fail"):
        judged = "pass"
    total_ms = _number(log.get("latency_ms"))
    if total_ms is None and isinstance(trace.get("latency_ms"), dict):
        total_ms = _number(trace["latency_ms"].get("total"))
    verdict = _derive_verdict(log, trace, answer=answer, judged=judged)
    if judged == "pass" and not verdict.get("ok"):
        judged = "fail"
    tier = str(log.get("tier") or log.get("route") or "")
    if not tier and isinstance(trace.get("route"), dict):
        tier = str(trace["route"].get("tier") or "")
    route = str(log.get("route") or tier)

    raw_steps = None
    steps_source = ""
    for candidate, source in ((log.get("steps"), "flow-steps"),
                              (log.get("trace"), "flow-trace"),
                              (trace.get("steps"), "trace-steps")):
        if isinstance(candidate, list) and candidate:
            raw_steps, steps_source = candidate, source
            break
    if raw_steps is not None:
        steps = _normalize_steps(raw_steps)
    else:
        steps = _infer_steps(log, trace, answer=answer, evidence_n=evidence_n,
                             judged=judged, total_ms=total_ms, verdict=verdict)
        steps_source = "inferred"
    # 审校步骤若没单独写 layer，用整轮判词的 layer 补上（前端按四层着色）
    for step in steps:
        if step["step"] == "verify" and not step.get("layer"):
            step["layer"] = str(verdict.get("layer") or "")

    usage_file = (Path(usage_file) if usage_file is not None
                  else Path(log_dir) / "llm_usage.jsonl")
    model_calls, tokens, usage_note = _usage_stats(log, total_ms, usage_file)

    warnings = []
    if not log:
        warnings.append("没有找到 flow 每轮日志，只有旧 tracing 记录")
    if steps_source == "inferred":
        warnings.append("flow 日志没有记录 steps；时间轴按已有字段还原，分步耗时未知")
    if trace_warning:
        warnings.append(trace_warning)
    if judged == "fail" and not verdict.get("layer"):
        warnings.append("日志没有记录失败层（Verdict.layer）")

    return {
        "ok": True,
        "turn_id": tid,
        "question": question or str(trace.get("question") or ""),
        "answer": answer,
        "tier": tier,
        "route": route,
        "judged": judged,
        "latency_ms": _round_ms(total_ms),
        "steps": steps,
        "steps_source": steps_source,
        "evidence_ids": evidence_ids,
        "evidence_n": evidence_n,
        "confidence": log.get("confidence") or None,
        "verdict": verdict,
        "refusal_state": log.get("refusal_state") or None,
        "failure_layer": verdict.get("layer") or None,
        "cache_hit": bool(log.get("cache_hit")),
        "slots": log.get("slots") if isinstance(log.get("slots"), dict) else None,
        "ts": log.get("ts") or trace.get("created_at") or "",
        "metrics": {
            "total_ms": _round_ms(total_ms),
            "model_calls": model_calls,
            "model_calls_estimated": model_calls is not None,
            "model_calls_note": usage_note,
            "tokens": tokens,
            "cost_yuan": None,
            "cost_note": ("scripts/audit_cost.py 只按模型/日期汇总 tokens，"
                          "没有单价，无法折算金额；这里不估算成本。"),
        },
        "sources": {
            "flow_log": log_path.name if log_path else "",
            "trace": trace_path.name if trace_path else "",
            "trace_matched_by": matched_by,
        },
        "warnings": warnings,
    }


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".svg": "image/svg+xml",
        ".webp": "image/webp",
        ".js": "text/javascript; charset=utf-8",
        ".css": "text/css; charset=utf-8",
    }

    def log_message(self, fmt, *args):                            # noqa: D401
        if "/api/" in (args[0] if args else ""):
            sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    # ---- 工具 ----
    def _send_json(self, payload, status=200):
        if status >= 500:
            detail = payload.get("error") if isinstance(payload, dict) else ""
            _log_error(getattr(self, "path", ""), RuntimeError(str(detail or "HTTP 500")))
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_UPLOAD * 2:
            raise ValueError("请求体过大")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    # ---- 身份 ----
    def _bearer(self):
        raw = self.headers.get("Authorization") or ""
        if raw.lower().startswith("bearer "):
            return raw[7:].strip()
        return ""

    def _current_user(self):
        try:
            return _accounts().resolve(self._bearer())
        except Exception:                                        # noqa: BLE001
            traceback.print_exc()
            return None

    def _client_ip(self):
        # 经 Cloudflare 穿透时，对端地址恒为 127.0.0.1，真实来源在这个头里
        return (self.headers.get("CF-Connecting-IP") or self.client_address[0] or "").strip()

    def _need_login(self):
        return self._send_json({"ok": False, "error": "请先登录", "need_login": True}, 401)

    # ---- 路由 ----
    def do_GET(self):                                            # noqa: N802
        path_only = urlparse(self.path).path
        if path_only.startswith("/api/") and path_only not in PUBLIC_GET:
            user = self._current_user()
            if user is None:
                return self._need_login()
            if path_only == "/api/auth/me":
                payload = _user_payload(user)
                return self._send_json({"ok": True, "user": payload, "quota": payload["quota"]})
            if path_only == "/api/kbs":
                return self._send_json({"ok": True, "kbs": _kbs(user)})
            if path_only == "/api/settings/llm":
                _load_env()
                from ragbot import accounts
                from ragbot.credentials import mask_key
                data = accounts.get_llm_settings(user.id)
                return self._send_json({
                    "ok": True, "has_key": bool(data["api_key"]),
                    "api_key": mask_key(data["api_key"]),
                    "chat_model": data["chat_model"],
                    "server_key": bool(os.environ.get("ZHIPUAI_API_KEY")),
                })
        if path_only.startswith("/api/library/") or path_only == "/api/workspace":
            from design_crane import presentation
            params = parse_qs(urlparse(self.path).query)
            try:
                if path_only == "/api/workspace":
                    result = presentation.workspace_get(user.id)
                elif path_only == "/api/library/overview":
                    ids = [x for x in (params.get("ids") or [""])[0].split(",") if x]
                    ids = [x for x in ids if _kb_for(x, user) is not None]
                    result = presentation.library_overview(ids)
                elif path_only.startswith("/api/library/kb/"):
                    _require_kb(unquote(path_only[len("/api/library/kb/"):]), user)
                    result = presentation.library_detail(unquote(path_only[len("/api/library/kb/"):]),
                        source=(params.get("source") or [""])[0], query=(params.get("q") or [""])[0],
                        offset=(params.get("offset") or [0])[0], citation_id=(params.get("citation_id") or [""])[0])
                else:
                    return self._send_json({"ok": False, "error": "未知资料接口"}, 404)
                return self._send_json(result)
            except PermissionError as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 403)
            except (ValueError, OSError) as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 400)
        if path_only == "/api/mindmap":
            _load_env()
            params = parse_qs(urlparse(self.path).query)
            kb_id = (params.get("kb") or [""])[0].strip()
            if not kb_id:
                return self._send_json({"ok": False, "error": "缺少 kb 参数"}, 400)
            try:
                _require_kb(kb_id, user)
                return self._send_json(_mindmap(
                    kb_id,
                    refresh=(params.get("refresh") or [""])[0] == "1",
                    model=(params.get("model") or [""])[0].strip(),
                    user=user,
                ))
            except PermissionError as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 403)
            except Exception as exc:                            # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, 400)
        if path_only == "/api/graph":
            _load_env()
            from ragbot.knowledge_graph import build as build_graph
            params = parse_qs(urlparse(self.path).query)
            kb_id = (params.get("kb") or [""])[0].strip()
            if not kb_id:
                return self._send_json({"ok": False, "error": "缺少 kb 参数"}, 400)
            try:
                limit = int((params.get("limit") or ["70"])[0])
            except ValueError:
                limit = 70
            force = (params.get("refresh") or [""])[0] == "1"
            if force:
                build_graph.cache_clear()
            try:
                _require_kb(kb_id, user)
                # 知识网络是词共现统计，不调用模型；不需要 API Key。
                data = build_graph(kb_id, max(20, min(100, limit)), force)
                from ragbot.kb import find_kb
                meta = find_kb(kb_id)
                data["kb_name"] = (meta.display_name or meta.kb_id) if meta else kb_id
                data["profile"] = meta.profile if meta else ""
                return self._send_json({"ok": True, **data})
            except PermissionError as exc:
                return self._send_json({"ok": False, "error": str(exc)}, 403)
            except Exception as exc:                            # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, 400)
        if path_only in ("/api/outline", "/api/outline/excerpt"):
            _load_env()
            from design_crane import outline as outline_mod
            params = parse_qs(urlparse(self.path).query)
            kb_id = (params.get("kb") or [""])[0].strip()
            if not kb_id:
                return self._send_json({"ok": False, "error": "缺少 kb 参数"}, 400)
            try:
                _require_kb(kb_id, user)
                if path_only.endswith("/excerpt"):
                    data = outline_mod.excerpt(
                        kb_id,
                        region=(params.get("region") or [""])[0].strip(),
                        year=(params.get("year") or [""])[0].strip(),
                        source_file=(params.get("file") or [""])[0].strip(),
                        section=(params.get("section") or [""])[0].strip(),
                        limit=(params.get("limit") or ["12"])[0],
                    )
                else:
                    data = outline_mod.build(
                        kb_id,
                        region=(params.get("region") or [""])[0].strip(),
                        year=(params.get("year") or [""])[0].strip(),
                        query=(params.get("q") or [""])[0].strip(),
                    )
                    data["facets"] = outline_mod.facets(kb_id)
                data["ok"] = True
                return self._send_json(data)
            except Exception as exc:                         # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, 400)
        if self.path.startswith("/api/job/"):
            from ragbot import jobs

            job = jobs.get(self.path.rsplit("/", 1)[-1])
            return self._send_json({"ok": bool(job), "job": job})
        if self.path.startswith("/api/kb/") and self.path.endswith("/sources"):
            kb_id = self.path[len("/api/kb/"):-len("/sources")]
            try:
                _require_kb(kb_id, user)
                return self._send_json(_sources(kb_id))
            except Exception as exc:                             # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, 400)
        route = urlparse(self.path)
        if route.path.startswith("/api/trace/"):
            turn_id = unquote(route.path[len("/api/trace/"):]).strip()
            if not turn_id:
                return self._send_json({"ok": False, "error": "找不到这条轨迹"}, 404)
            try:
                tree = _trace_tree(turn_id)
            except Exception as exc:                             # noqa: BLE001
                traceback.print_exc()
                return self._send_json(
                    {"ok": False, "error": f"读取轨迹失败：{type(exc).__name__}"}, 500)
            if tree is None:
                return self._send_json({"ok": False, "error": "找不到这条轨迹"}, 404)
            return self._send_json(tree)
        if route.path == "/api/tools":
            from ragbot.tools import describe

            return self._send_json({"ok": True, "tools": describe()})
        if route.path == "/api/feedback":
            query = parse_qs(route.query)
            try:
                limit = max(1, min(1000, int((query.get("limit") or ["200"])[0])))
            except ValueError:
                limit = 200
            try:
                return self._send_json(_feedback_recent(limit))
            except Exception as exc:                             # noqa: BLE001
                traceback.print_exc()
                return self._send_json({"ok": False, "error": str(exc)}, 500)
        if route.path == "/api/trust":
            try:
                return self._send_json(_trust())
            except Exception as exc:                             # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, 500)
        if route.path == "/api/exam/structure":
            try:
                return self._send_json(_exam_structure())
            except Exception as exc:                             # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, 500)
        if route.path == "/api/exam/examples":
            try:
                return self._send_json(_exam_examples(parse_qs(route.query)))
            except Exception as exc:                             # noqa: BLE001
                return self._send_json({"ok": False, "error": str(exc)}, 500)
        if self.path in ("/api/health", "/api/kbs"):
            try:
                return self._send_json(ROUTES[("GET", self.path)]({}))
            except Exception as exc:                             # noqa: BLE001
                traceback.print_exc()
                return self._send_json({"ok": False, "error": str(exc)}, 500)
        return SimpleHTTPRequestHandler.do_GET(self)

    def _answer_within_slots(self, handler, payload, user):
        """问答专用通道：并发跑，但有上限。其余接口仍走全局锁。

        为什么不串行：一次问答要几秒，串行等于「第二个人必须等第一个人答完」。
        为什么仍有上限：没有上限的话，人一多就会把上游 API 打爆、把内存吃满，
        而且用户看到的是一动不动——不如直接告诉他现在人多。
        """
        if not ASK_SLOTS.acquire(timeout=ASK_WAIT_SECONDS):
            return self._send_json({"ok": False, "error": "现在问的人有点多，稍等几秒再试"}, 429)
        try:
            denied = _admit(user)
            if denied is not None:
                return self._send_json(denied[1], denied[0])
            result = handler(payload, user)
            # 缓存命中不扣额度：同一句重问不该消耗用户的次数
            if not (isinstance(result, dict) and result.get("cache_hit")):
                _accounts().consume(user.id, "asks")
            return self._send_json(result)
        finally:
            ASK_SLOTS.release()

    def _stage_stream(self, handler, payload, user):
        if not str(payload.get("question") or "").strip():
            return self._send_json({"ok": False, "error": "问题不能为空"}, 400)
        if len(str(payload.get("question"))) > 2000:
            return self._send_json({"ok": False, "error": "问题请控制在 2000 字以内"}, 400)
        if not ASK_SLOTS.acquire(timeout=ASK_WAIT_SECONDS):
            return self._send_json({"ok": False, "error": "当前请求较多，请稍后再试"}, 429)
        try:
            denied = _admit(user)
        except Exception:
            ASK_SLOTS.release()
            raise
        if denied is not None:
            ASK_SLOTS.release()
            return self._send_json(denied[1], denied[0])
        events = queue.Queue()
        cancelled = threading.Event()

        def on_token(piece):
            # 浏览器关掉 / 点了停止：下一个片段就把生成掐断，别白烧 token
            if cancelled.is_set():
                from ragbot.llm import GenerationCancelled
                raise GenerationCancelled()
            events.put(("token", {"text": piece}))

        def execute():
            from design_crane.stage_events import capture
            completed = []
            suggestions = None
            def report(event):
                nonlocal suggestions
                if event.get('step')=='suggestions': suggestions=event.get('items')
                if event.get("status") in ("done", "error"):
                    completed.append(event)
                events.put(("stage", event))
            try:
                from ragbot.llm import capture_tokens
                with capture(report), capture_tokens(on_token):
                    result = handler(payload, user)
                if result.get("cache_hit"):
                    completed.append({"step": "cache", "label": "复用已有回答", "status": "done", "detail": "精确命中已有结果，未重新生成"})
                elif not completed and result.get("clarify"):
                    completed.append({"step": "clarify", "label": "确认问题范围", "status": "done", "detail": "需要补充资料范围后继续"})
                result["processing"] = completed
                from design_crane.citation_format import recommendation_cache
                result['suggestions']=None if result.get('refused') else recommendation_cache(user.id,payload,result,suggestions)
                if not result.get("cache_hit"):
                    _accounts().consume(user.id, "asks")
                events.put(("result", result))
            except Exception as exc:
                from ragbot.llm import GenerationCancelled
                if not isinstance(exc, GenerationCancelled):
                    _log_error("/api/ask/events", exc, user_id=user.id)
                    events.put(("error", {"error": str(exc), "ok": False}))
            finally:
                ASK_SLOTS.release()
                events.put(("end", {}))
        threading.Thread(target=execute, daemon=True).start()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            self.wfile.write('event: stage\ndata: {"step":"prepare","label":"确认资料范围","status":"running"}\n\n'.encode("utf-8"))
            self.wfile.flush()
            while True:
                try:
                    kind, data = events.get(timeout=10)
                except queue.Empty:
                    self.wfile.write(b": keepalive" + bytes((10, 10))); self.wfile.flush(); continue
                if kind == "end":
                    break
                self.wfile.write(("event: "+kind+"\ndata: "+json.dumps(data, ensure_ascii=False)+"\n\n").encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            cancelled.set()   # 浏览器关了：让生成侧在下一个片段处停下，不要白跑完

    def _translate_stream(self, payload, user):
        if not str(payload.get("text") or "").strip():
            return self._send_json({"ok": False, "error": "没有可翻译的文本"}, 400)
        events = queue.Queue()

        def on_token(piece):
            events.put(("token", {"text": piece}))

        def execute():
            try:
                from ragbot.llm import capture_tokens
                with capture_tokens(on_token):
                    result = _translate(payload, user)
                events.put(("result", result))
            except Exception as exc:                            # noqa: BLE001
                events.put(("error", {"error": str(exc)}))
            finally:
                events.put(("end", {}))

        threading.Thread(target=execute, daemon=True).start()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                try:
                    kind, data = events.get(timeout=10)
                except queue.Empty:
                    self.wfile.write(b": keepalive" + bytes((10, 10))); self.wfile.flush(); continue
                if kind == "end":
                    break
                self.wfile.write(("event: " + kind + chr(10) + "data: " + json.dumps(data, ensure_ascii=False) + chr(10) + chr(10)).encode("utf-8"))
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def do_POST(self):                                           # noqa: N802
        path = urlparse(self.path).path
        try:
            if path in PUBLIC_POST:
                payload = self._body()
                handler = _auth_login if path == "/api/auth/login" else _auth_register
                return self._send_json(handler(payload, self._client_ip()))

            token = self._bearer()
            user = self._current_user()
            if user is None:
                return self._need_login()

            if path == "/api/auth/logout":
                _accounts().logout(token)
                return self._send_json({"ok": True})

            if path == "/api/translate/events":
                return self._translate_stream(self._body(), user)

            if path == "/api/translate":
                return self._send_json(_translate(self._body(), user))

            if path == "/api/settings/llm":
                payload = self._body()
                from ragbot import accounts
                api_key = payload.get("api_key")
                if api_key is not None:
                    api_key = str(api_key).strip()
                    if api_key and len(api_key) < 8:
                        raise ValueError("API Key 太短，请检查是否复制完整")
                model = str(payload.get("chat_model") or "").strip().lower()
                if model and model not in ALLOWED_MODELS:
                    raise ValueError("不支持的对话模型")
                data = accounts.set_llm_settings(user.id, api_key=api_key, chat_model=model or None)
                from ragbot.credentials import mask_key
                return self._send_json({"ok": True, "has_key": bool(data["api_key"]),
                                        "api_key": mask_key(data["api_key"]),
                                        "chat_model": data["chat_model"]})

            if path == "/api/settings/llm/test":
                _load_env()
                payload = self._body()
                from ragbot import accounts
                from ragbot.credentials import use_api_key
                from ragbot.llm import chat_once, use_model
                stored = accounts.get_llm_settings(user.id)
                key = str(payload.get("api_key") or "").strip() or stored["api_key"]
                if not key and not user.is_admin:
                    raise PermissionError("请先填写你自己的智谱 API Key，再测试连接")
                model = str(payload.get("chat_model") or stored["chat_model"] or "glm-4-flash").strip()
                with use_api_key(key), use_model(model):
                    reply = chat_once([{"role": "user", "content": "只回复两个字：可用"}], retries=1)
                return self._send_json({"ok": True, "reply": (reply or "").strip()[:40]})

            # 自助改密码 / 换邮箱：都要先验证当前密码
            if path == "/api/auth/password":
                payload = self._body()
                _accounts().change_password(
                    user.id, str(payload.get("old") or ""),
                    str(payload.get("new") or ""), keep_token=token)
                return self._send_json({"ok": True})
            if path == "/api/auth/email":
                payload = self._body()
                updated = _accounts().change_email(
                    user.id, str(payload.get("password") or ""),
                    str(payload.get("email") or ""))
                return self._send_json({"ok": True, "user": _user_payload(updated)})

            if path == "/api/workspace":
                from design_crane import presentation
                try:
                    return self._send_json(presentation.workspace_save(user.id, self._body()))
                except presentation.ConflictError as exc:
                    return self._send_json({"ok": False, "error": str(exc)}, 409)
            if path == "/api/library/locate":
                from design_crane.presentation import library_detail
                payload=self._body()
                _require_kb(str(payload.get('kb_id') or ''), user)
                return self._send_json(library_detail(str(payload.get('kb_id') or ''),
                    source=str(payload.get('source') or ''), citation_id=str(payload.get('citation_id') or ''),
                    quote=str(payload.get('quote') or '')[:12000]))
            if path in ("/api/ask/events", "/api/task/events"):
                return self._stage_stream(_task if path == "/api/task/events" else _ask, self._body(), user)
            if path in ("/api/kbs/rename", "/api/kbs/delete"):
                from design_crane import library_admin
                payload = self._body()
                kb_id = str(payload.get("kb_id") or "")
                meta = _kb_for(kb_id, user, write=True)
                if meta is None or (meta.shared and not user.is_admin):
                    return self._send_json({"ok": False, "error": "无权修改这个知识库"}, 403)
                try:
                    if path.endswith("rename"):
                        result = library_admin.rename(str(payload.get("kb_id") or ""),
                                                      str(payload.get("name") or ""))
                    else:
                        result = library_admin.remove(str(payload.get("kb_id") or ""),
                                                      str(payload.get("confirm") or ""))
                except library_admin.LibraryError as exc:
                    return self._send_json({"ok": False, "error": str(exc)}, 400)
                return self._send_json(result)
            if path == "/api/library/remove-source":
                payload = self._body()
                kb_id = str(payload.get("kb_id") or "")
                meta = _kb_for(kb_id, user, write=True)
                if meta is None or (meta.shared and not user.is_admin):
                    return self._send_json({"ok": False, "error": "无权删除这个知识库的文档"}, 403)
                from design_crane.presentation import remove_document
                with _LOCK:
                    result = remove_document(str(payload.get("kb_id") or ""), str(payload.get("source") or ""), str(payload.get("confirm") or ""))
                return self._send_json(result)
            handler = ROUTES.get(("POST", path))
            if handler is None:
                return self._send_json({"ok": False, "error": "未知接口"}, 404)

            payload = self._body()
            # 问答、解释、任务都走并发槽 + 额度/限流：都是一次真实的模型调用
            if path in ("/api/ask", "/api/explain", "/api/task"):
                ids = payload.get("kb_ids") if isinstance(payload.get("kb_ids"), list) else [payload.get("kb_id")]
                for kb_id in ids or []:
                    if kb_id:
                        _require_kb(str(kb_id), user)
                return self._answer_within_slots(handler, payload, user)
            with _LOCK:
                result = handler(payload, user)
            return self._send_json(result)
        except TooManyAttempts as exc:
            return self._send_json({"ok": False, "error": str(exc)}, 429)
        except PermissionError as exc:
            return self._send_json({"ok": False, "error": str(exc)}, 403)
        except Exception as exc:                                 # noqa: BLE001
            if type(exc).__name__ == "AuthError":
                return self._send_json({"ok": False, "error": str(exc)}, 400)
            traceback.print_exc()
            _log_error(path, exc, user_id=getattr(locals().get("user"), "id", ""))
            return self._send_json({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, 400)


def _start_warmup():
    """后台预热：BM25 索引 + 向量库连接。

    大库冷启动建一次 BM25 要 20 秒，这 20 秒会压在当时提问的人身上。
    启动时先热一遍，第一个用户感知到的就是「热」的那 0.2 秒。
    环境变量 RAGBOT_WARM_BM25=0 可关掉（内存紧张时）。
    """
    if os.environ.get("RAGBOT_WARM_BM25") == "0":
        return
    import threading

    def work():
        try:
            from ragbot import kb as kb_mod
            from ragbot import retrievers
            metas = sorted(kb_mod.discover_kbs(), key=lambda m: m.chunk_count, reverse=True)[:3]
            for meta in metas:
                try:
                    started = time.perf_counter()
                    retrievers.warm_bm25([meta.kb_id])
                    print(f"[warm] BM25 {meta.kb_id} ({meta.chunk_count} 片) "
                          f"{time.perf_counter() - started:.1f}s", flush=True)
                except Exception:                            # noqa: BLE001
                    continue
            if metas:
                # 大纲也预热：第一次打开「资料大纲」时不用再等 4–5 秒建树
                try:
                    from design_crane import outline as outline_mod
                    started = time.perf_counter()
                    outline_mod.build(metas[0].kb_id)
                    print(f"[warm] outline {metas[0].kb_id} "
                          f"{time.perf_counter() - started:.1f}s", flush=True)
                except Exception:                            # noqa: BLE001
                    pass
        except Exception:                                    # noqa: BLE001
            traceback.print_exc()

    threading.Thread(target=work, daemon=True, name="warmup").start()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8863)
    parser.add_argument("--host", default="127.0.0.1",
                        help="默认只绑本机；给局域网用才设 0.0.0.0")
    parser.add_argument("--no-api", action="store_true", help="只发静态文件，不接后端")
    args = parser.parse_args()
    if args.no_api:
        ROUTES.clear()
    else:
        try:
            if _accounts().count_users() == 0:
                print("还没有任何账号。打开页面注册即可使用（无需邀请码）。", flush=True)
        except Exception:                                        # noqa: BLE001
            traceback.print_exc()
    handler = partial(Handler, directory=str(BASE))
    print(f"RAGBot 前端: http://{args.host}:{args.port}/  （API {'关闭' if args.no_api else '开启'}）",
          flush=True)
    if not args.no_api:
        _start_warmup()

    with ThreadingHTTPServer((args.host, args.port), handler) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
