"""Presentation workspace: user-owned folders/notes and read-only parsed documents."""
from __future__ import annotations

import json
import os
import sqlite3
import time
import uuid
import hashlib
from dataclasses import asdict
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def _db():
    path = Path(os.environ.get("RAGBOT_WORKSPACE_DB") or ROOT / "data/workspace/presentation.sqlite")
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, timeout=10)
    connection.execute("CREATE TABLE IF NOT EXISTS workspaces (owner TEXT PRIMARY KEY, revision INTEGER NOT NULL, body TEXT NOT NULL)")
    try:
        with connection:
            yield connection
    finally:
        connection.close()


def workspace_get(owner):
    with _db() as db:
        row = db.execute("SELECT revision,body FROM workspaces WHERE owner=?", (owner,)).fetchone()
    return {"ok": True, "revision": row[0] if row else 0,
            "workspace": json.loads(row[1]) if row else {"folders": [], "notes": []}}


class ConflictError(ValueError):
    pass


def workspace_save(owner, payload):
    body = payload.get("workspace")
    if not isinstance(body, dict) or not isinstance(body.get("folders"), list) or not isinstance(body.get("notes"), list):
        raise ValueError("工作空间格式无效")
    if len(body["folders"]) > 200 or len(body["notes"]) > 1000:
        raise ValueError("工作空间条目过多，请导出整理后重试")
    folders, notes = [], []
    seen = set()
    for row in body["folders"]:
        if not isinstance(row, dict) or not str(row.get("name", "")).strip():
            raise ValueError("资料夹名称不能为空")
        key = str(row.get("id") or uuid.uuid4().hex)[:80]
        if key in seen:
            raise ValueError("资料夹标识重复")
        seen.add(key)
        folders.append({"id": key, "name": str(row["name"]).strip()[:60],
                        "kbIds": list(dict.fromkeys(str(x)[:100] for x in row.get("kbIds", [])))[:300],
                        "createdAt": row.get("createdAt") or int(time.time()*1000)})
    seen.clear()
    for row in body["notes"]:
        if not isinstance(row, dict):
            raise ValueError("笔记格式无效")
        key = str(row.get("id") or uuid.uuid4().hex)[:80]
        if key in seen:
            raise ValueError("笔记标识重复")
        seen.add(key)
        notes.append({"id": key, "title": str(row.get("title") or "未命名笔记")[:160],
                      "body": str(row.get("body") or "")[:200000],
                      "createdAt": row.get("createdAt") or int(time.time()*1000),
                      "updatedAt": row.get("updatedAt") or int(time.time()*1000),
                      "origin": row.get("origin") if isinstance(row.get("origin"), dict) else None})
    text = json.dumps({"folders": folders, "notes": notes}, ensure_ascii=False)
    if len(text.encode("utf-8")) > 4*1024*1024:
        raise ValueError("笔记空间过大，请先导出归档")
    with _db() as db:
        db.execute("BEGIN IMMEDIATE")
        row = db.execute("SELECT revision FROM workspaces WHERE owner=?", (owner,)).fetchone()
        current = row[0] if row else 0
        if payload.get("revision") != current:
            raise ConflictError("另一个窗口更新了笔记，请重新加载后再保存；当前草稿仍保留")
        db.execute("INSERT OR REPLACE INTO workspaces VALUES(?,?,?)", (owner, current+1, text))
    return {"ok": True, "revision": current+1}


def kb_documents(kb_id):
    from design_crane.library_text import documents
    return documents(kb_id)


def library_detail(kb_id, source="", query="", offset=0, limit=50000, citation_id="", quote=""):
    from design_crane.library_text import locate_text
    meta, documents = kb_documents(kb_id)
    focus = None
    citation = None
    if citation_id:
        from ragbot.citation import locate
        citation = locate(kb_id, citation_id)
        if citation: source = citation.get("source_file") or source
    chosen = next((row for row in documents if row["name"] == source), None) if source else (documents[0] if documents else None)
    if citation and chosen:
        focus = locate_text(chosen["text"], citation.get("text", ""), citation.get("char_start"), citation.get("char_end"))
        if focus: offset = max(0, focus["start"] - 2500)
    if not focus and quote and chosen:
        focus = locate_text(chosen['text'], quote[:12000])
        if focus: offset = max(0, focus['start'] - 2500)
    offset = max(0, int(offset))
    limit = max(100, min(50000, int(limit)))
    content = chosen["text"] if chosen else ""
    matches = []
    if query:
        for row in documents:
            start, count = 0, 0
            lower, needle = row["text"].casefold(), query.casefold()
            while count < 50:
                at = lower.find(needle, start)
                if at < 0:
                    break
                matches.append({"source": row["name"], "offset": at, "text": row["text"][max(0,at-60):at+180]})
                start, count = at+max(1,len(needle)), count+1
            if len(matches) >= 150:
                break
    return {"ok": True, "kb_id": kb_id, "name": meta.display_name or kb_id,
            "description": meta.description or "", "profile": meta.profile or "", "chunks": meta.chunk_count,
            "documents": [{k:v for k,v in row.items() if k not in ("text", "sections")} for row in documents],
            "source": chosen["name"] if chosen else "", "text": content[offset:offset+limit],
            "offset": offset, "next_offset": offset+limit if offset+limit < len(content) else None,
            "total_chars": len(content), "matches": matches[:150], "focus": focus,
            "citation_id": citation_id, "location_available": bool(focus),
            "reading_note": "解析后的正文" if documents else "此库尚未保留可读取的解析正文"}


def library_overview(kb_ids):
    from design_crane.insights import overview
    return overview(kb_ids, kb_documents)


def remove_document(kb_id, source, confirm):
    """Admin-only caller. Snapshot vectors + metadata before deleting one exact source."""
    from ragbot.citation import _open
    from ragbot.kb import find_kb

    meta = find_kb(kb_id)
    if meta is None or not source or confirm != source:
        raise ValueError("请确认知识库与文档名")
    if meta.profile == "tabular":
        raise ValueError("结构化数据源需连同表格索引维护，当前入口不执行删除")
    folder = Path(meta.path)
    parent_path = folder / "parents.json"
    parents = json.loads(parent_path.read_text(encoding="utf-8-sig"))
    matching = [key for key,row in parents.get("parents", {}).items()
                if (row.get("source_file") or row.get("source")) == source]
    if not matching:
        raise ValueError("该文档不在此知识库中")
    collection = _open(kb_id)._collection
    rows = collection.get(where={"source_file": source}, include=["documents","metadatas","embeddings"])
    if not rows.get("ids"):
        rows = collection.get(where={"source": source}, include=["documents","metadatas","embeddings"])
    if not rows.get("ids"):
        raise ValueError("无法准确关联该文档的检索片段，未改动知识库")
    embeddings = rows.get("embeddings")
    vectors = embeddings.tolist() if hasattr(embeddings, "tolist") else embeddings
    if vectors is None:
        raise ValueError("无法备份原始向量，未执行删除")
    files = [parent_path, folder/"kb_meta.json", folder/"sources.json"]
    originals = {path.name: path.read_bytes() if path.exists() else None for path in files}
    backup_root = Path(os.environ.get("RAGBOT_WORKSPACE_DB") or ROOT/"data/workspace/presentation.sqlite").parent/"source_backups"
    backup = backup_root/(time.strftime("%Y%m%d-%H%M%S")+'-'+uuid.uuid4().hex[:10])
    backup.mkdir(parents=True,exist_ok=False)
    (backup/"vectors.json").write_text(json.dumps({"kb_id":kb_id,"source":source,"ids":rows["ids"],"documents":rows["documents"],"metadatas":rows["metadatas"],"embeddings":vectors},ensure_ascii=False),encoding="utf-8")
    for name,content in originals.items():
        if content is not None:(backup/name).write_bytes(content)
    def write(path,body):
        temporary=path.with_name(path.name+'.presentation-tmp')
        try:
            temporary.write_text(json.dumps(body,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
            os.replace(temporary,path)
        finally:
            if temporary.exists():temporary.unlink()
    try:
        collection.delete(ids=rows["ids"])
        for key in matching:parents["parents"].pop(key,None)
        write(parent_path,parents)
        canonical = json.loads(originals["kb_meta.json"]) if originals["kb_meta.json"] is not None else asdict(meta)
        canonical.update(chunk_count=collection.count(),parents_count=len(parents["parents"]),
                         corpus_sha256=hashlib.sha256(json.dumps(parents,ensure_ascii=False,sort_keys=True).encode()).hexdigest(),
                         corpus_sha_method="parsed_parents_after_source_removal")
        write(folder/"kb_meta.json",canonical)
        if originals["sources.json"] is not None:
            manifest=json.loads(originals["sources.json"]);manifest.get("sources",{}).pop(source,None);write(folder/"sources.json",manifest)
    except Exception:
        collection.upsert(ids=rows["ids"],documents=rows["documents"],metadatas=rows["metadatas"],embeddings=vectors)
        for path in files:
            content=originals[path.name]
            if content is None:
                if path.exists():path.unlink()
            else:path.write_bytes(content)
        raise
    from ragbot import retrievers
    for name in ("_build_bm25", "_build_bm25_for"):
        clear=getattr(getattr(retrievers,name,None),"cache_clear",None)
        if clear:clear()
    return {"ok":True,"removed":len(rows["ids"]),"chunk_count":canonical["chunk_count"],"backup":backup.name}
