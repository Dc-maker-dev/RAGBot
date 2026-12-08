"""Request-local public execution events; no model reasoning is exposed."""
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
import time

_sink = ContextVar("presentation_stage_sink", default=None)
LABELS = {"retrieve": "检索相关资料", "extract": "提取关键依据", "generate": "组织回答", "verify": "核对答案与出处"}


def active():
    return _sink.get() is not None


def emit(event):
    callback = _sink.get()
    if callback is not None: callback(event)


@contextmanager
def capture(callback):
    token = _sink.set(callback)
    try:
        yield
    finally:
        _sink.reset(token)


def observe(handlers):
    callback = _sink.get()
    if callback is None:
        return handlers
    output = {}
    for name, handler in handlers.items():
        def wrap(name, handler):
            @wraps(handler)
            def run(*args, **kwargs):
                callback({"step": name, "label": LABELS.get(name, name), "status": "running"})
                start = time.perf_counter()
                try:
                    value = handler(*args, **kwargs)
                except Exception:
                    callback({"step": name, "label": LABELS.get(name, name), "status": "error", "ms": round((time.perf_counter()-start)*1000)})
                    raise
                detail = (f"找到 {len(value)} 条依据" if name == "retrieve" and isinstance(value, list)
                          else "已完成本阶段处理")
                callback({"step": name, "label": LABELS.get(name, name), "status": "done", "detail": detail, "ms": round((time.perf_counter()-start)*1000)})
                return value
            run.__self__ = getattr(handler, "__self__", None)
            return run
        output[name] = wrap(name, handler)
    return output
