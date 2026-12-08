# -*- coding: utf-8 -*-
"""从一个库自己保存的原文重建（= 回滚/修复）。

为什么不是"快照回滚"（C11, 2026-11-24）：
    整库快照要复制 1 GB 数据，成本高、还容易和向量库版本绑死。
    但上传页早就会把原始文件收进库目录的 `_source/`——**有原文就能重建**，
    重建出来的库等于"回到一个干净状态"，比快照更可靠。

做法：
    1. 用 `_source/` 建一个临时库（同 kb_id / profile / 切片策略）；
    2. 把旧库改名为 `<名字>_old_<时间>`（不删）；
    3. 临时库改名成正式目录。

用法：
    python -B -X utf8 scripts/rebuild_kb.py --kb migration_c1 --dry-run
    python -B -X utf8 scripts/rebuild_kb.py --kb migration_c1
"""
from __future__ import annotations

import json
import shutil
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


def rebuild_from_sources(kb_dir, *, embedder, keep_backup: bool = True,
                         dry_run: bool = False) -> dict:
    kb_dir = Path(kb_dir)
    src = kb_dir / "_source"
    if not src.is_dir() or not any(src.iterdir()):
        raise FileNotFoundError(f"{kb_dir} 没有 _source/，无法从原文重建")
    meta = json.loads((kb_dir / "kb_meta.json").read_text(encoding="utf-8"))
    files = sorted(p.name for p in src.iterdir() if p.suffix.lower() in (".txt", ".md"))
    if not files:
        raise FileNotFoundError("_source/ 里没有 .txt/.md")
    if dry_run:
        return {"dry_run": True, "files": files, "kb_id": meta.get("kb_id")}

    from scripts.build_kb import _make_chunker, build_kb

    tmp = kb_dir.with_name(kb_dir.name + "__rebuild_tmp")
    if tmp.exists():
        shutil.rmtree(tmp)
    meta_new = build_kb(src, tmp, kb_id=meta["kb_id"], profile=meta["profile"],
                        chunker=_make_chunker(meta.get("chunker") or "heading_tree", {}),
                        embedder=embedder,
                        collection_name=meta.get("collection_name") or "langchain")

    old = None
    if keep_backup:
        old = kb_dir.with_name(f"{kb_dir.name}_old_{time.strftime('%Y%m%d-%H%M%S')}")
        kb_dir.rename(old)
    else:
        shutil.rmtree(kb_dir)
    tmp.rename(kb_dir)
    return {"kb_id": meta.get("kb_id"), "files": files,
            "chunk_count": meta_new.get("chunk_count"),
            "backup": str(old) if old else "", "rebuilt_into": str(kb_dir)}
