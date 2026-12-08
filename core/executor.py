"""平台任务执行器：同平台按提交顺序串行，不同平台可以并行。"""

import threading
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor


class PlatformExecutor:
    def __init__(self):
        self._executors: dict[str, ThreadPoolExecutor] = {}
        self._guard = threading.Lock()

    def _get_executor(self, platform: str) -> ThreadPoolExecutor:
        with self._guard:
            executor = self._executors.get(platform)
            if executor is None:
                executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=f"crawler-{platform}")
                self._executors[platform] = executor
            return executor

    def submit(self, platform: str, target: Callable, *args, **kwargs) -> Future:
        return self._get_executor(platform).submit(target, *args, **kwargs)

    def shutdown(self, wait: bool = False) -> None:
        with self._guard:
            executors = list(self._executors.values())
            self._executors.clear()
        for executor in executors:
            executor.shutdown(wait=wait, cancel_futures=not wait)
