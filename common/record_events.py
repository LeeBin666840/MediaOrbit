"""Optional task-scoped notifications after a record has been committed.

No subscriber means no logging; existing web callers keep their current behavior.
Task IDs also allow records saved in worker threads to reach the right listener.
"""
from contextlib import contextmanager
import logging
import threading

_listeners = {}
_lock = threading.RLock()


@contextmanager
def observe_records(task_id, callback):
    with _lock:
        if task_id in _listeners:
            raise RuntimeError("任务已注册结果监听")
        _listeners[task_id] = callback
    try:
        yield
    finally:
        with _lock:
            _listeners.pop(task_id, None)


def record_saved(dataset, record):
    with _lock:
        callback = _listeners.get(record.get("task_id"))
    if callback is not None:
        try:
            callback(dataset, record)
        except Exception as error:
            # Observability must never turn a committed write into a crawl failure.
            logging.getLogger(__name__).warning("结果已保存，但详细日志输出失败：%s", type(error).__name__)
