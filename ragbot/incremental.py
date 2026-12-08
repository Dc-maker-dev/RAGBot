# -*- coding: utf-8 -*-
"""增量维护知识库：往已有库里加一份文件，或按文件删掉，不用整库重建。

为什么要有这个（2026-11-24）：
    主线库 17,735 块，加一份新公告要全量重建，十几分钟 + 花钱；
    公告又会撤销、会更新版本。没有增量，产品永远停在「一次性 demo 库」。

设计取舍：
    * 改动只在自己建的库（data/kbs/*）上做，不动 vector_db_merged 这类历史库；
    * 每份文件登记在库目录的 `sources.json` 里（文件名 → sha256 / 块数 / 父章 id）；
    * 加文件不改 `corpus_sha256` 的算法，而是**整体换成一个由清单算出的新值**，
      这样缓存会自然失效（答案可能已经变了）。清单里会标明 `corpus_sha_method`。

用法（代码）：
    from ragbot.incremental import append_file, remove_source
    append_file(kb_dir, new_txt, embedder=ZhipuEmbeddings())

命令行见 `scripts/append_kb.py`。
"""
from __future__ import annotations

import hashlib
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

MANIFEST = "sources.json"
SCHEMA_VERSION = 1


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=1) + "\n",
                    encoding="utf-8")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()


def load_manifest(kb_dir: Path) -> dict:
    path = Path(kb_dir) / MANIFEST
    if path.exists():
        return _read_json(path)
    return {"schema_version": SCHEMA_VERSION, "sources": {}}


def _corpus_sha(manifest: dict) -> str:
    h = hashlib.sha256()
    for name in sorted(manifest["sources"]):
        h.update(name.encode("utf-8"))
        h.update(b"\0")
        h.update(manifest["sources"][name]["sha256"].encode("ascii"))
        h.update(b"\0")
    return h.hexdigest()


def _next_file_index(kb_dir: Path, manifest: dict) -> int:
    """下一个文件序号。

    不能只看清单：老库没有 sources.json，清单是空的，
    从 0 开始会和已有的 `__0000_xxxx` 撞 id（实测把原库第一块覆盖了）。
    所以还要看 parents.json 里已经用掉的序号。
    """
    used = [v.get("file_index", 0) for v in manifest["sources"].values()]
    parents_path = Path(kb_dir) / "parents.json"
    if parents_path.exists():
        for key in _read_json(parents_path).get("parents", {}):
            m = re.search(r"__(\d{4})_", key)
            if m:
                used.append(int(m.group(1)))
    return (max(used) + 1) if used else 0


def _load_modules():
    from scripts.build_kb import (_PrecomputedEmbeddings, _chunk_one, _make_chunker,
                                  _section_label, _split_long, strip_site_chrome)
    from ragbot.kb import KBMeta
    return (_PrecomputedEmbeddings, _chunk_one, _make_chunker, _section_label,
            _split_long, strip_site_chrome, KBMeta)


def append_file(kb_dir, path, *, embedder, force: bool = False,
                min_quality: float = 0.0) -> dict:
    """把一份 txt/md 追加进已有库；返回更新后的 kb_meta 摘要。

    幂等：同文件名同 sha 且清单里已有 → 直接跳过（除非 force=True）。
    """
    (_Pre, _chunk_one, _make_chunker, _section_label, _split_long,
     strip_site_chrome, KBMeta) = _load_modules()

    kb_dir = Path(kb_dir)
    path = Path(path)
    meta = _read_json(kb_dir / "kb_meta.json")
    kb_id = meta["kb_id"]
    collection = meta.get("collection_name") or "langchain"
    manifest = load_manifest(kb_dir)

    sha = _sha256(path)
    old = manifest["sources"].get(path.name)
    if old and old.get("sha256") == sha and not force:
        return {"skipped": True, "reason": "同一文件同一内容已在清单里", "kb_id": kb_id}
    if old and force:
        remove_source(kb_dir, path.name)

    body = strip_site_chrome(path.read_text(encoding="utf-8-sig"))
    if not body.strip():
        raise ValueError(f"{path.name} 是空文件")

    chunker = _make_chunker(meta.get("chunker") or "heading_tree", {})
    chunks = _chunk_one(body, chunker)
    if not chunks:
        raise ValueError(f"{path.name} 切不出任何片段")

    file_index = _next_file_index(kb_dir, manifest)
    parent_id = f"{kb_id}__{file_index:04d}_parent"
    texts, ids, metadatas = [], [], []
    seq = 0
    for chunk_index, (text, start, end, chunk_meta) in enumerate(chunks):
        for piece, piece_start in _split_long(text, start):
            chunk_id = f"{kb_id}__{file_index:04d}_{seq:04d}"
            seq += 1
            from .chunk_quality import keep as _keep

            if not _keep(piece, min_quality):
                continue
            texts.append(piece)
            ids.append(chunk_id)
            metadatas.append({
                "source_file": path.name,
                "source": path.name,
                "section": _section_label(chunk_meta),
                "section_order": chunk_index,
                "chunk_id": chunk_id,
                "parent_id": parent_id,
                "kb_id": kb_id,
                "profile": meta.get("profile", ""),
                "char_len": len(piece),
                "char_start": piece_start,
                "char_end": piece_start + len(piece),
            })

    vectors = embedder.embed_documents(texts)
    if len(vectors) != len(texts):
        raise ValueError("embedder 返回的向量条数与切片数不一致")

    from langchain_chroma import Chroma

    store = Chroma(persist_directory=str(kb_dir),
                   embedding_function=_Pre(vectors),
                   collection_name=collection)
    store.add_texts(texts=texts, metadatas=metadatas, ids=ids)

    parents_path = kb_dir / "parents.json"
    parents = _read_json(parents_path) if parents_path.exists() else {"schema_version": 1,
                                                                      "parents": {}}
    parents["parents"][parent_id] = {
        "parent_id": parent_id,
        "text": body.strip(),
        "section": "（全文）",
        "source_file": path.name,
        "source": path.name,
        "kb_id": kb_id,
        "profile": meta.get("profile", ""),
    }
    _write_json(parents_path, parents)

    manifest["sources"][path.name] = {
        "sha256": sha,
        "file_index": file_index,
        "chunks": len(texts),
        "parent_id": parent_id,
        "added_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
    }
    _write_json(kb_dir / MANIFEST, manifest)

    meta["chunk_count"] = int(meta.get("chunk_count", 0)) + len(texts)
    meta["parents_count"] = len(parents["parents"])
    meta["built_at"] = time.strftime("%Y-%m-%d")
    meta["corpus_sha256"] = _corpus_sha(manifest)
    meta["corpus_sha_method"] = "manifest"
    _write_json(kb_dir / "kb_meta.json", meta)
    return {"skipped": False, "added_chunks": len(texts), "kb_id": kb_id,
            "chunk_count": meta["chunk_count"]}


def remove_source(kb_dir, source_name: str) -> dict:
    """按文件名删掉一个来源（片段 + 父章 + 清单），并更新计数。"""
    kb_dir = Path(kb_dir)
    meta = _read_json(kb_dir / "kb_meta.json")
    collection = meta.get("collection_name") or "langchain"
    manifest = load_manifest(kb_dir)

    entry = manifest["sources"].pop(source_name, None)
    if entry is None:
        return {"removed": 0, "reason": "清单里没有这个来源"}

    import chromadb

    client = chromadb.PersistentClient(path=str(kb_dir))
    col = client.get_collection(collection)
    before = col.count()
    col.delete(where={"source_file": source_name})
    after = col.count()

    parents_path = kb_dir / "parents.json"
    if parents_path.exists():
        parents = _read_json(parents_path)
        parents["parents"].pop(entry.get("parent_id", ""), None)
        _write_json(parents_path, parents)

    _write_json(kb_dir / MANIFEST, manifest)
    meta["chunk_count"] = after
    meta["built_at"] = time.strftime("%Y-%m-%d")
    meta["corpus_sha256"] = _corpus_sha(manifest)
    meta["corpus_sha_method"] = "manifest"
    _write_json(kb_dir / "kb_meta.json", meta)
    return {"removed": before - after, "chunk_count": after}


def list_sources(kb_dir) -> dict:
    return load_manifest(kb_dir)["sources"]


__all__ = ["append_file", "remove_source", "list_sources", "load_manifest"]
