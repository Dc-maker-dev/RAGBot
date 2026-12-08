# -*- coding: utf-8 -*-
"""把一份 CSV 登记成「结构化表格库」：只存源表 + 元数据，不建向量。

为什么（H3，2026-11-24）：
    表格题走 pandas 受限聚合后，根本不需要向量库；
    建 Chroma 反而慢、还要 embedding 钱。所以表格库只需要：
        data/kbs/<kb_id>/_source/xxx.csv
        kb_meta.json（table_csv 指向它）
    路由时 `table_route.csv_for()` 就能找到，`answer_table()` 直接算。

注意：
    * 没有 Chroma collection，意味着**回退 RAG 时会失败**——
      所以只对"确实要按表格算"的数据用这种方式；
    * 需要同时能检索原文的表格，仍走 build_kb 的 row 切片。
"""
from __future__ import annotations

import json
import shutil
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KBS_ROOT = ROOT / "data" / "kbs"


def register_table_kb(csv_path, kb_id: str, display_name: str = "") -> dict:
    csv_path = Path(csv_path)
    if csv_path.suffix.lower() != ".csv":
        raise ValueError("只接受 .csv（先跑 scripts/normalize_table.py 规范化）")
    import pandas as pd

    frame = pd.read_csv(csv_path, nrows=5)
    out_dir = KBS_ROOT / kb_id
    source_dir = out_dir / "_source"
    if out_dir.exists() and any(out_dir.iterdir()):
        raise FileExistsError(f"{out_dir} 已存在且非空")
    source_dir.mkdir(parents=True, exist_ok=True)
    target = source_dir / csv_path.name
    shutil.copy2(csv_path, target)

    rows = int(sum(1 for _ in csv_path.open(encoding="utf-8")) - 1)
    meta = {
        "kb_id": kb_id,
        "profile": "tabular",
        "embed_model": "",
        "dim": 0,
        "collection_name": "",
        "projection": "",
        "chunker": "row",
        "chunk_count": max(rows, 0),
        "parents_count": 0,
        "built_at": time.strftime("%Y-%m-%d"),
        "table_csv": str(Path("_source") / csv_path.name),
        "description": f"结构化表格库：{csv_path.name} · {rows} 行 · {len(frame.columns)} 列",
    }
    (out_dir / "kb_meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1)
                                          + "\n", encoding="utf-8")
    try:
        rel = str(out_dir.relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        rel = str(out_dir)
    return {"kb_id": kb_id, "dir": rel, "rows": rows,
            "columns": list(frame.columns), "display_name": display_name or kb_id}


__all__ = ["register_table_kb"]
