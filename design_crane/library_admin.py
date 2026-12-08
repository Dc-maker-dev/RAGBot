# -*- coding: utf-8 -*-
"""知识库改名与移除（2026-12-07）。

产品上资料卡片需要一个「⋯ → 重命名 / 移除」；这里只做两件最小的事：

1. **改名**：改 kb_registry.json 里的 display_name（没有清单就改 kb_meta.json），
   目录、collection、chunk 一个都不动。
2. **移除**：先从清单里摘掉，再尽量把目录移进 data/kbs/_trash/。
   * 目录在 data/ 下 → 移进回收站，可手动找回；
   * 目录在别处（例如用户自己的 文/vector_db）→ **只摘清单，不动文件**，
     避免误删用户仓库外的东西；
   * 符号链接 / junction 一律不移动，只摘清单。
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
REGISTRY = DATA_DIR / "kb_registry.json"
TRASH = DATA_DIR / "kbs" / "_trash"


class LibraryError(ValueError):
    """参数不合法或找不到库；serve 会把它翻成 400。"""


def _read_registry() -> dict:
    try:
        return json.loads(REGISTRY.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"schema_version": 1, "kbs": []}


def _write_registry(data: dict) -> None:
    REGISTRY.parent.mkdir(parents=True, exist_ok=True)
    tmp = REGISTRY.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(REGISTRY)


def _entry(kb_id: str) -> tuple[dict, dict | None]:
    data = _read_registry()
    for entry in data.get("kbs") or []:
        if str(entry.get("kb_id") or "") == kb_id:
            return data, entry
    return data, None


def _kb_dir(entry: dict | None, kb_id: str) -> Path | None:
    if entry and entry.get("dir"):
        path = (ROOT / str(entry["dir"])).resolve()
        return path
    try:
        from ragbot.kb import find_kb

        meta = find_kb(kb_id)
        return Path(meta.path).resolve() if meta else None
    except Exception:                                            # noqa: BLE001
        return None


def rename(kb_id: str, name: str) -> dict:
    kb_id = (kb_id or "").strip()
    name = " ".join((name or "").split())
    if not kb_id:
        raise LibraryError("缺少 kb_id")
    if not name:
        raise LibraryError("名称不能为空")
    if len(name) > 40:
        raise LibraryError("名称请控制在 40 个字以内")

    data, entry = _entry(kb_id)
    if entry is not None:
        entry["display_name"] = name
        _write_registry(data)
    else:
        path = _kb_dir(None, kb_id)
        meta_file = path / "kb_meta.json" if path else None
        if not meta_file or not meta_file.is_file():
            raise LibraryError(f"找不到知识库 {kb_id}")
        try:
            meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LibraryError("这个库没有可读的 kb_meta.json，无法改名") from exc
        meta["display_name"] = name
        meta_file.write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    return {"ok": True, "kb_id": kb_id, "name": name}


def remove(kb_id: str, confirm: str) -> dict:
    """移除一个库。confirm 必须精确等于 kb_id 或它的显示名。"""
    kb_id = (kb_id or "").strip()
    if not kb_id:
        raise LibraryError("缺少 kb_id")

    data, entry = _entry(kb_id)
    if entry is None:
        raise LibraryError(f"找不到知识库 {kb_id}")
    display = str(entry.get("display_name") or kb_id)
    if (confirm or "").strip() not in (kb_id, display):
        raise LibraryError(f"请输入「{display}」以确认移除")

    data["kbs"] = [row for row in data.get("kbs") or []
                   if str(row.get("kb_id") or "") != kb_id]
    _write_registry(data)

    path = _kb_dir(entry, kb_id)
    moved_to = ""
    kept = True
    if path and path.exists():
        under_data = True
        try:
            path.relative_to(DATA_DIR.resolve())
        except ValueError:
            under_data = False
        # junction / symlink 不搬：移动它可能动到仓库外真正的目录
        if under_data and not path.is_symlink():
            TRASH.mkdir(parents=True, exist_ok=True)
            target = TRASH / f"{kb_id}-{time.strftime('%Y%m%d-%H%M%S')}"
            shutil.move(str(path), str(target))
            moved_to = str(target)
            kept = False
    try:
        from design_crane import outline

        outline.clear_cache()
    except Exception:                                            # noqa: BLE001
        pass
    return {"ok": True, "kb_id": kb_id, "moved_to": moved_to, "files_kept": kept}
