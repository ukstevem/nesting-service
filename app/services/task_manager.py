import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Optional

import structlog

log = structlog.get_logger()


@dataclass
class TaskInfo:
    status: str          # pending | running | completed | failed
    progress: Dict[str, Any] = field(default_factory=dict)
    result: Optional[Any] = None
    error: Optional[str] = None


class TaskManager:
    def __init__(self, max_concurrent_jobs: int = 2):
        self._executor = ThreadPoolExecutor(max_workers=max_concurrent_jobs)
        self._tasks: Dict[str, TaskInfo] = {}
        self._lock = threading.Lock()

    def submit(self, fn: Callable, *args, **kwargs) -> str:
        task_id = secrets.token_hex(6)
        with self._lock:
            self._tasks[task_id] = TaskInfo(status="pending")

        def _run():
            with self._lock:
                self._tasks[task_id].status = "running"
            try:
                result = fn(*args, **kwargs)
                with self._lock:
                    self._tasks[task_id].status = "completed"
                    self._tasks[task_id].result = result
            except Exception as exc:
                log.error("nesting_task_failed", task_id=task_id, error=str(exc))
                with self._lock:
                    self._tasks[task_id].status = "failed"
                    self._tasks[task_id].error = str(exc)

        self._executor.submit(_run)
        return task_id

    def update_progress(self, task_id: str, progress: Dict[str, Any]) -> None:
        with self._lock:
            if task_id in self._tasks:
                self._tasks[task_id].progress = progress

    def get_task(self, task_id: str) -> Optional[TaskInfo]:
        with self._lock:
            return self._tasks.get(task_id)

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False)


# Module-level singleton — imported by routers
task_manager: Optional[TaskManager] = None


def init_task_manager(max_concurrent_jobs: int) -> TaskManager:
    global task_manager
    task_manager = TaskManager(max_concurrent_jobs=max_concurrent_jobs)
    return task_manager
