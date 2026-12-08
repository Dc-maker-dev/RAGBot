# -*- coding: utf-8 -*-
"""把一个已建好的知识库打包/导入，方便个人迁移或小范围测试分发（不经过 Git）。

    python scripts/share_kb.py export --kb policy_cn_exam --out policy_cn_exam.zip
    python scripts/share_kb.py import --zip policy_cn_exam.zip

导入后，这个账号可以看到并使用它；如果注册表里标记 shared，则所有登录账号可读。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if __package__ in (None, ""):
    sys.path.insert(0, str(ROOT))

from ragbot import registry
from ragbot.kb import find_kb


def _entry(kb_id: str) -> dict:
    data = json.loads((ROOT / "data" / "kb_registry.json").read_text(encoding="utf-8"))
    for row in data.get("kbs", []):
        if row.get("kb_id") == kb_id:
            return row
    raise SystemExit(f"注册表里没有 {kb_id}")


def export_kb(kb_id: str, out: Path) -> None:
    meta = find_kb(kb_id)
    if meta is None:
        raise SystemExit(f"找不到知识库 {kb_id}")
    src = Path(meta.path)
    if not (src / "chroma.sqlite3").exists():
        raise SystemExit(f"{src} 不像一个向量库（缺 chroma.sqlite3）")
    entry = _entry(kb_id)
    out.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        z.writestr("kb.json", json.dumps(entry, ensure_ascii=False, indent=2))
        for path in src.rglob("*"):
            if path.is_file():
                z.write(path, "kb/" + path.relative_to(src).as_posix())
    print(f"已导出 {kb_id} -> {out}（{out.stat().st_size/1024/1024:.1f} MB）")


def import_kb(zip_path: Path, kb_id: str = "", name: str = "") -> None:
    target_root = ROOT / "data" / "kbs"
    target_root.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            if any(n.startswith("/") or ".." in Path(n).parts for n in names):
                raise SystemExit("压缩包包含不安全路径")
            z.extractall(tmp)
        temp = Path(tmp)
        entry = json.loads((temp / "kb.json").read_text(encoding="utf-8"))
        new_id = kb_id or entry.get("kb_id") or zip_path.stem
        target = target_root / new_id
        if target.exists():
            raise SystemExit(f"目标已存在：{target}；请先移走或换 --kb-id")
        shutil.copytree(temp / "kb", target)
    entry["kb_id"] = new_id
    entry["dir"] = target.relative_to(ROOT).as_posix()
    if name:
        entry["display_name"] = name
    registry.add(entry)
    print(f"已导入 {new_id} -> {target}")
    print("重启服务（或刷新资料页）后即可看到这个知识库。")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p1 = sub.add_parser("export")
    p1.add_argument("--kb", required=True)
    p1.add_argument("--out", required=True, type=Path)
    p2 = sub.add_parser("import")
    p2.add_argument("--zip", required=True, type=Path)
    p2.add_argument("--kb-id", default="")
    p2.add_argument("--name", default="")
    args = parser.parse_args()
    if args.cmd == "export":
        export_kb(args.kb, args.out)
    else:
        import_kb(args.zip, args.kb_id, args.name)


if __name__ == "__main__":
    main()
