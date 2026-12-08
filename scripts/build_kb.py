# -*- coding: utf-8 -*-
"""从一个 txt 语料目录 + 一条 profile，建一个**隔离**的知识库目录。

产物（全部落在 `kb_out_dir` 里）：

    chroma.sqlite3    Chroma 持久化库（collection 名可指定，默认 langchain）
    parents.json      父章索引（schema_version = 1，与 ragbot.store 的读法一致）
    kb_meta.json      库身份（字段与 ragbot.kb.KBMeta 对齐）
    build_meta.json   建库统计（chunks / parents / sources）

三条设计约束：

1. **隔离**：一个库一个目录，调用方给 `kb_out_dir`；不读写全局 VECTOR_DB_DIR。
2. **幂等**：同一个 `kb_out_dir` 重复 build 会先整目录重建，不会追加重复记录。
3. **可测**：`chunker` / `embedder` 都能注入；默认才用 ragbot.chunkers 和智谱。
   `ragbot.chunkers` 缺席（GPT 还没交）时，退回本文件的 paragraph_pack 兜底。

用法（真实建库时才需要 ZHIPUAI_API_KEY）：

    python scripts/build_kb.py data/raw_literary data/kb_literary \
        --kb-id literary_cn --profile literary
"""
from __future__ import annotations

import argparse
import gc
import hashlib
import json
import re
import shutil
import sys
from datetime import date
from pathlib import Path
from typing import Callable

from langchain_core.embeddings import Embeddings

from ragbot.config import EMBED_MODEL
from ragbot import chunk_quality
from ragbot.field_index import extract_fields
from ragbot.webtext import strip_site_chrome

TARGET_CHARS = 700
PARENTS_SCHEMA_VERSION = 1
# 语料目录里可选的元数据边车：{"民法典.txt": {"year": 2020, "authority": "全国人大"}}
# 切片写入 Chroma 时并进去，出处才能渲染成「《民法典》·2020年·发布机构：…」。
DOC_META_FILE = "_doc_meta.json"
_DOC_META_KEYS = {"year", "authority", "region", "doc_type"}
# embedding-3 单条输入有上限；法规里会出现 1.7 万字没有「第X条」断点的长块，
# 直接送去会 400/1210。建库时统一把超长块按句末/换行再切。
MAX_EMBED_CHARS = 1800


def _split_long(text: str, start: int, max_chars: int = MAX_EMBED_CHARS):
    """把超长块按句末/换行切到 max_chars 以内，返回 [(子串, 原文字符起点)]。"""
    if len(text) <= max_chars:
        return [(text, start)]
    pieces = []
    cursor = 0
    while cursor < len(text):
        end = min(cursor + max_chars, len(text))
        if end < len(text):
            cut = max(text.rfind(ch, cursor, end) for ch in "。；\n")
            cut = end if cut <= cursor + max_chars // 2 else cut + 1
        else:
            cut = end
        pieces.append((text[cursor:cut], start + cursor))
        cursor = cut
    return pieces

def _read_doc_meta(src: Path) -> tuple[dict, dict]:
    """读语料目录里的 `_doc_meta.json`，返回 (默认字段, 逐文件字段)。

    `"*"` 键是整库默认值（例如所有技术文档共用同一个发布机构）。
    """
    path = src / DOC_META_FILE
    if not path.is_file():
        return {}, {}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ValueError(f"{DOC_META_FILE} 不是合法 JSON：{exc}") from exc
    if not isinstance(raw, dict):
        raise ValueError(f"{DOC_META_FILE} 顶层必须是 {{文件名: {{字段: 值}}}}")
    default = raw.pop("*", {}) if isinstance(raw.get("*"), dict) else {}
    if default:
        unknown = set(default) - _DOC_META_KEYS
        if unknown:
            raise ValueError(f"{DOC_META_FILE} 里 * 有未知字段：{sorted(unknown)}")
    out: dict[str, dict] = {}
    for name, fields in raw.items():
        if not isinstance(fields, dict):
            raise ValueError(f"{DOC_META_FILE} 里 {name} 的值必须是对象")
        extra = {k: v for k, v in fields.items() if k in _DOC_META_KEYS}
        unknown = set(fields) - _DOC_META_KEYS
        if unknown:
            raise ValueError(f"{DOC_META_FILE} 里 {name} 有未知字段：{sorted(unknown)}")
        if "year" in extra and not isinstance(extra["year"], int):
            raise ValueError(f"{DOC_META_FILE} 里 {name}.year 必须是整数")
        out[name] = extra
    return default, out


# profile id → ragbot.chunkers 里的策略名（profile 加载失败时的兜底映射）
_PROFILE_STRATEGY = {
    "policy_notice": "heading_tree",
    "literary": "paragraph_pack",
    "legal_contract": "clause",
    "technical_doc": "heading_tree",
    "textbook": "heading_tree",
    "tabular": "row",
    "unknown": "paragraph_pack",
}


# ---------------------------------------------------------------------------
# 兜底切片器：ragbot.chunkers 不可用时的 paragraph_pack
# ---------------------------------------------------------------------------

def _builtin_paragraph_pack(text: str, target_chars: int = TARGET_CHARS) -> list[str]:
    """按空行分段，累积到约 target_chars 字为一片。

    这是 `ragbot.chunkers.paragraph_pack` 的极简替身：不产生 offset / meta，
    只保证「不切断段落」和「片长大约 700 字」。真正的偏移量信息由 chunkers 提供。
    """
    if target_chars < 1:
        raise ValueError("target_chars 必须 >= 1")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not normalized:
        return []
    paragraphs = [p.strip() for p in re.split(r"\n[ \t]*\n+", normalized) if p.strip()]
    chunks: list[str] = []
    buffer: list[str] = []
    size = 0
    for paragraph in paragraphs:
        if buffer and size >= target_chars:
            chunks.append("\n\n".join(buffer))
            buffer, size = [], 0
        buffer.append(paragraph)
        size += len(paragraph)
    if buffer:
        chunks.append("\n\n".join(buffer))
    return chunks


# ---------------------------------------------------------------------------
# profile / chunker 解析
# ---------------------------------------------------------------------------

def _resolve_profile(profile: str) -> tuple[str, str | None, dict]:
    """把 profile（id 或 yaml 路径）解析成 (id, strategy, params)。

    profile 是可选增强：加载器缺失 / 未知类型时不让建库失败，按 id 本身兜底。
    """
    raw = str(profile)
    try:
        from ragbot.profiles import load_profile, resolve_by_type

        if raw.lower().endswith((".yaml", ".yml")):
            loaded = load_profile(Path(raw))
        else:
            loaded = resolve_by_type(raw)
    except Exception:
        # 加载器缺席、YAML 校验失败、未知 id …… 都退回「按 id 猜策略」
        return raw, None, {}
    if loaded is None:
        return raw, None, {}
    return loaded.id, loaded.chunk.get("strategy"), dict(loaded.chunk.get("params") or {})


def _make_chunker(strategy: str | None, params: dict) -> Callable[[str], list]:
    """优先用 ragbot.chunkers；ImportError 时退回内置 paragraph_pack。"""
    try:
        from ragbot import chunkers
    except ImportError:
        return _builtin_paragraph_pack

    name = strategy or "paragraph_pack"
    chunker = getattr(chunkers, name, None)
    if not callable(chunker):
        chunker = chunkers.paragraph_pack
        params = {}
    if params:
        return lambda text, _fn=chunker, _params=dict(params): _fn(text, **_params)
    return chunker


def _normalize_chunks(result) -> list[tuple[str, int, int, dict]]:
    """统一 chunker 输出：Chunk 对象 / dict / 纯字符串 → (text, start, end, meta)。"""
    normalized: list[tuple[str, int, int, dict]] = []
    for item in result or []:
        if isinstance(item, str):
            text, start, end, meta = item, -1, -1, {}
        elif isinstance(item, dict):
            text = item.get("text", "")
            start = int(item.get("start", -1))
            end = int(item.get("end", -1))
            meta = item.get("meta") or item.get("metadata") or {}
        else:
            text = getattr(item, "text", "")
            start = int(getattr(item, "start", -1))
            end = int(getattr(item, "end", -1))
            meta = getattr(item, "meta", None) or {}
        text = (text or "").strip()
        if text:
            normalized.append((text, start, end, meta if isinstance(meta, dict) else {}))
    return normalized


def _chunk_one(text: str, chunker: Callable[[str], list]) -> list[tuple[str, int, int, dict]]:
    """切一份文本。策略切不出来（例如把 row 用在散文上）时退回段落打包。"""
    try:
        chunks = _normalize_chunks(chunker(text))
    except Exception:
        chunks = []
    if not chunks and text.strip():
        chunks = _normalize_chunks(_builtin_paragraph_pack(text))
    return chunks


def _section_label(meta: dict) -> str:
    """从 chunker 的 meta 里提炼一个可读的章节名，供 Doc.section 使用。"""
    section = meta.get("section")
    if isinstance(section, str) and section.strip():
        return section.strip()
    heading_path = meta.get("heading_path")
    if isinstance(heading_path, (list, tuple)) and heading_path:
        return " > ".join(str(part) for part in heading_path)
    if meta.get("clause_no"):
        return str(meta["clause_no"])
    para_start, para_end = meta.get("para_start"), meta.get("para_end")
    if para_start is not None:
        return f"段{para_start}-{para_end}" if para_end is not None else f"段{para_start}"
    if meta.get("row_index") is not None:
        return f"行{meta['row_index']}"
    return "-"


# ---------------------------------------------------------------------------
# embedder 辅助
# ---------------------------------------------------------------------------

class _PrecomputedEmbeddings(Embeddings):
    """把已经算好的向量交给 Chroma，避免 add_texts 再调一次模型。"""

    def __init__(self, vectors: list[list[float]]):
        self._vectors = vectors

    def embed_documents(self, texts):
        if len(texts) != len(self._vectors):
            raise ValueError(
                f"预计算向量数 {len(self._vectors)} 与待写入文本数 {len(texts)} 不一致"
            )
        return self._vectors

    def embed_query(self, text):
        raise RuntimeError("建库用的预计算 embedder 不支持查询；请用库自己的 embedder")


def _chunker_fingerprint() -> str:
    """切片算法指纹；ragbot.chunkers 不可用时留空（兜底切片器本身很简单）。"""
    try:
        from ragbot.chunkers import fingerprint

        return fingerprint()
    except Exception:                                            # noqa: BLE001
        return ""


def _embed_model_name(embedder) -> str:
    for attr in ("model_name", "model", "name"):
        value = getattr(embedder, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return EMBED_MODEL


def _release_store(store) -> None:
    """停掉 Chroma 的 System 并清进程级缓存。

    Windows 下不这么做，同一进程里重建同一目录会报 WinError 5（文件被占用）。
    私有 API 的用法与 scripts/ingest.py 的 staging 切换保持一致。
    """
    client = getattr(store, "_client", None)
    if client is None:
        return
    system = getattr(client, "_system", None)
    try:
        if system is not None:
            system.stop()
    finally:
        clear = getattr(client, "clear_system_cache", None)
        if callable(clear):
            clear()
    del store
    gc.collect()


# ---------------------------------------------------------------------------
# 目录 / JSON 辅助
# ---------------------------------------------------------------------------

def _prepare_out_dir(src: Path, out: Path) -> None:
    """幂等：整目录重建。先做几个防手滑的路径检查。"""
    src_resolved = src.resolve()
    out_resolved = out.resolve()
    if src_resolved == out_resolved:
        raise ValueError("输出目录不能与语料目录相同")
    if out_resolved.parent == out_resolved:
        raise ValueError("拒绝把文件系统根目录当成知识库目录")
    if src_resolved.is_relative_to(out_resolved):
        raise ValueError("输出目录不能是语料目录的父目录（重建会删掉语料）")
    if out_resolved.exists() and not out_resolved.is_dir():
        raise ValueError(f"输出路径已存在且不是目录：{out_resolved}")
    if out_resolved.exists():
        shutil.rmtree(out_resolved)
    out_resolved.mkdir(parents=True, exist_ok=True)


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# 主流程
# ---------------------------------------------------------------------------

def build_kb(
    src_dir: Path,
    kb_out_dir: Path,
    *,
    kb_id: str,
    profile: str,
    chunker: Callable[[str], list] | None = None,
    embedder: Embeddings | None = None,
    collection_name: str = "langchain",
    min_quality: float = 0.0,
) -> dict:
    """从 `src_dir` 下的 txt 建一个隔离知识库，返回写进 kb_meta.json 的 dict。

    - `chunker(text)`：可选；为空时用 profile 指定的 ragbot.chunkers 策略。
    - `embedder`：可选；为空时用 ragbot.embeddings.ZhipuEmbeddings()（会联网）。
    """
    if not kb_id or not str(kb_id).strip():
        raise ValueError("kb_id 不能为空")
    src = Path(src_dir)
    out = Path(kb_out_dir)
    if not src.is_dir():
        raise ValueError(f"语料目录不存在或不是目录：{src}")

    _prepare_out_dir(src, out)

    files = sorted(path for path in src.rglob("*.txt") if path.is_file())
    if not files:
        raise ValueError(f"语料目录下没有 .txt：{src}")

    doc_meta_default, doc_meta = _read_doc_meta(src)
    known_names = {path.name for path in files}
    unknown_files = set(doc_meta) - known_names
    if unknown_files:
        raise ValueError(f"{DOC_META_FILE} 指向了不存在的文件：{sorted(unknown_files)}")

    profile_id, strategy, params = _resolve_profile(profile)
    chunker_fn = chunker or _make_chunker(strategy, params)
    if embedder is None:
        from ragbot.embeddings import ZhipuEmbeddings

        embedder = ZhipuEmbeddings()

    texts: list[str] = []
    metadatas: list[dict] = []
    ids: list[str] = []
    parents: dict[str, dict] = {}
    used_files = 0
    corpus = hashlib.sha256()

    for file_index, path in enumerate(files):
        body = strip_site_chrome(path.read_text(encoding="utf-8-sig"))
        relative = path.relative_to(src).as_posix()
        corpus.update(relative.encode("utf-8"))
        corpus.update(b"\0")
        corpus.update(body.encode("utf-8"))
        corpus.update(b"\0")

        chunks = _chunk_one(body, chunker_fn) if body.strip() else []
        if not chunks:
            continue

        used_files += 1
        extra = {**doc_meta_default, **doc_meta.get(path.name, {})}
        parent_id = f"{kb_id}__{file_index:04d}_parent"
        parents[parent_id] = {
            "parent_id": parent_id,
            "text": body.strip(),
            "section": "（全文）",
            "source_file": path.name,
            "source": relative,
            "kb_id": kb_id,
            "profile": profile_id,
            **extra,
        }

        seq = 0
        for chunk_index, (text, start, end, chunk_meta) in enumerate(chunks):
            for piece, piece_start in _split_long(text, start):
                if not chunk_quality.keep(piece, min_quality):
                    continue
                chunk_id = f"{kb_id}__{file_index:04d}_{seq:04d}"
                seq += 1
                texts.append(piece)
                ids.append(chunk_id)
                metadatas.append(
                    {
                        "source_file": path.name,
                        "source": relative,
                        "section": _section_label(chunk_meta),
                        "section_order": chunk_index,
                        "chunk_id": chunk_id,
                        "parent_id": parent_id,
                        "kb_id": kb_id,
                        "profile": profile_id,
                        "char_len": len(piece),
                        "char_start": piece_start,
                        "char_end": piece_start + len(piece),
                        # 字段索引（2026-11-24）：抽不到就空 {}，不猜。
                        "fields": json.dumps(extract_fields(piece), ensure_ascii=False),
                        **extra,
                    }
                )

    if not texts:
        raise ValueError(f"语料目录里没有可建库的非空文本：{src}")

    # ---- 向量化：一次批量算完，再交给 Chroma，避免重复调模型 ----
    vectors = embedder.embed_documents(texts)
    if len(vectors) != len(texts):
        raise ValueError(f"embedder 返回 {len(vectors)} 条向量，但切片有 {len(texts)} 条")
    widths = {len(vector) for vector in vectors}
    if len(widths) != 1:
        raise ValueError(f"embedder 返回的向量维度不一致：{sorted(widths)}")
    dim = widths.pop()

    # ---- 写 Chroma ----
    from langchain_chroma import Chroma

    store = Chroma(
        persist_directory=str(out),
        embedding_function=_PrecomputedEmbeddings(vectors),
        collection_name=collection_name,
    )
    try:
        store.add_texts(texts=texts, metadatas=metadatas, ids=ids)
    finally:
        _release_store(store)
    del store
    gc.collect()

    # ---- 写 parents.json ----
    _write_json(
        out / "parents.json",
        {"schema_version": PARENTS_SCHEMA_VERSION, "parents": parents},
    )

    meta = {
        "kb_id": kb_id,
        "profile": profile_id,
        "embed_model": _embed_model_name(embedder),
        "dim": dim,
        "collection_name": collection_name,
        "projection": "",
        "corpus_sha256": corpus.hexdigest(),
        "chunker": strategy,
        "chunker_sha256": _chunker_fingerprint(),
        "chunk_count": len(texts),
        "parents_count": len(parents),
        "built_at": date.today().isoformat(),
        "description": (
            f"{profile_id} 库：{used_files} 份文档 / "
            f"{len(texts)} 片段 / {len(parents)} 父章"
        ),
    }
    _write_json(out / "kb_meta.json", meta)

    # ---- build_meta.json：沿用现有库的 chunks / parents 口径 ----
    _write_json(
        out / "build_meta.json",
        {
            "sources": [str(src.resolve())],
            "chunks": len(texts),
            "parents": len(parents),
        },
    )
    return meta


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="从一个 txt 目录 + profile 建隔离知识库")
    parser.add_argument("src_dir", type=Path, help="语料目录（递归读 *.txt）")
    parser.add_argument("kb_out_dir", type=Path, help="知识库输出目录（会整目录重建）")
    parser.add_argument("--kb-id", required=True, help="库 id，会写进 kb_meta.json")
    parser.add_argument("--profile", required=True, help="profile id 或 yaml 路径")
    parser.add_argument("--collection-name", default="langchain", help="Chroma collection 名")
    args = parser.parse_args(argv)

    meta = build_kb(
        args.src_dir,
        args.kb_out_dir,
        kb_id=args.kb_id,
        profile=args.profile,
        collection_name=args.collection_name,
    )
    print(f"✅ 建库完成：{meta['chunk_count']} 片段 / {meta['parents_count']} 父章")
    print(f"   {args.kb_out_dir / 'kb_meta.json'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
