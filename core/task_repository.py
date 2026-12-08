"""SQLite 任务仓库：让任务历史在服务重启后仍可查询。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path

from common.paths import OUTPUT_ROOT
from core.base import TaskInfo


class TaskRepository:
    def __init__(self, db_path: Path | None = None):
        self.db_path = db_path or OUTPUT_ROOT / "state" / "crawler.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=30000")
        return conn

    @contextmanager
    def _connection(self):
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self._lock, self._connection() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS crawler_tasks (
                    task_id TEXT PRIMARY KEY,
                    platform TEXT NOT NULL,
                    mode TEXT NOT NULL,
                    login_type TEXT NOT NULL,
                    inputs_json TEXT NOT NULL,
                    max_items INTEGER NOT NULL,
                    include_comments INTEGER NOT NULL DEFAULT 0,
                    include_sub_comments INTEGER NOT NULL DEFAULT 0,
                    options_json TEXT NOT NULL DEFAULT '{}',
                    status TEXT NOT NULL,
                    counts_json TEXT NOT NULL DEFAULT '{}',
                    message TEXT NOT NULL DEFAULT '',
                    start_ts REAL NOT NULL DEFAULT 0,
                    end_ts REAL NOT NULL DEFAULT 0,
                    updated_ts REAL NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_status ON crawler_tasks(status)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_tasks_platform ON crawler_tasks(platform)")

    def save(self, task: TaskInfo) -> None:
        values = (
            task.task_id, task.platform, task.mode, task.login_type,
            json.dumps(task.keywords, ensure_ascii=False), task.max_items,
            int(task.include_comments), int(task.include_sub_comments),
            json.dumps(task.options, ensure_ascii=False), task.status,
            json.dumps(task.counts, ensure_ascii=False), task.message,
            task.start_ts, task.end_ts,
            time.time(),
        )
        with self._lock, self._connection() as conn:
            conn.execute(
                """
                INSERT INTO crawler_tasks (
                    task_id, platform, mode, login_type, inputs_json, max_items,
                    include_comments, include_sub_comments, options_json, status,
                    counts_json, message, start_ts, end_ts, updated_ts
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    platform=excluded.platform, mode=excluded.mode,
                    login_type=excluded.login_type, inputs_json=excluded.inputs_json,
                    max_items=excluded.max_items,
                    include_comments=excluded.include_comments,
                    include_sub_comments=excluded.include_sub_comments,
                    options_json=excluded.options_json, status=excluded.status,
                    counts_json=excluded.counts_json, message=excluded.message,
                    start_ts=excluded.start_ts, end_ts=excluded.end_ts,
                    updated_ts=excluded.updated_ts
                """,
                values,
            )

    @staticmethod
    def _decode(row: sqlite3.Row) -> TaskInfo:
        return TaskInfo(
            task_id=row["task_id"], platform=row["platform"],
            keywords=json.loads(row["inputs_json"] or "[]"), mode=row["mode"],
            login_type=row["login_type"], max_items=row["max_items"],
            include_comments=bool(row["include_comments"]),
            include_sub_comments=bool(row["include_sub_comments"]),
            options=json.loads(row["options_json"] or "{}"), status=row["status"],
            counts=json.loads(row["counts_json"] or "{}"), message=row["message"] or "",
            start_ts=row["start_ts"] or 0, end_ts=row["end_ts"] or 0,
        )

    def get(self, task_id: str) -> TaskInfo | None:
        with self._lock, self._connection() as conn:
            row = conn.execute("SELECT * FROM crawler_tasks WHERE task_id = ?", (task_id,)).fetchone()
        return self._decode(row) if row else None

    def list(self, limit: int = 1000) -> list[TaskInfo]:
        with self._lock, self._connection() as conn:
            rows = conn.execute(
                "SELECT * FROM crawler_tasks ORDER BY updated_ts DESC, rowid DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._decode(row) for row in rows]

    def delete(self, task_id: str) -> bool:
        with self._lock, self._connection() as conn:
            cursor = conn.execute("DELETE FROM crawler_tasks WHERE task_id = ?", (task_id,))
            return cursor.rowcount > 0
