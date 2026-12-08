# -*- coding: utf-8 -*-
"""后台任务：把「建库这种要等一两分钟」的活放到线程里，界面不卡。

用法：
    jid = start("建库", build_from_plan, plan, out_dir, kb_id="x", embedder=emb)
    get(jid)          # {"status": "running|done|error", "progress", "result", "error"}
    list_jobs()       # 最近的任务

边界：
    * 只在**当前进程**里有效；重启后内存里没有任务（状态文件还留着）；
    * 不提供取消（取消一个已经开始的 embedding 批次意义不大，反而可能留半写数据）；
    * 进度是"阶段式"的：开始 0.1、完成 1.0；不假装细粒度。
"""
from __future__ import annotations

import json
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
JOBS_DIR = ROOT / "data" / "jobs"
_JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


def _write(record: dict) -> None:
    try:
        JOBS_DIR.mkdir(parents=True, exist_ok=True)
        path = JOBS_DIR / f"{record['id']}.json"
        path.write_text(json.dumps(record, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def start(name: str, fn, *args, **kwargs) -> str:
    job_id = uuid.uuid4().hex[:12]
    record = {"id": job_id, "name": name, "status": "running", "progress": 0.1,
              "started_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
              "message": "已开始", "error": "", "result": None}
    with _LOCK:
        _JOBS[job_id] = record
    _write(record)

    def run():
        try:
            result = fn(*args, **kwargs)
            record.update(status="done", progress=1.0, message="完成", result=result)
        except Exception as exc:                                 # noqa: BLE001
            record.update(status="error", message="失败",
                          error=f"{type(exc).__name__}: {exc}")
        _write(record)

    threading.Thread(target=run, name=f"job-{job_id}", daemon=True).start()
    return job_id


def get(job_id: str) -> dict | None:
    with _LOCK:
        return _JOBS.get(job_id)


def list_jobs(limit: int = 20) -> list[dict]:
    with _LOCK:
        return sorted(_JOBS.values(), key=lambda r: r["started_at"], reverse=True)[:limit]


__all__ = ["start", "get", "list_jobs"]
