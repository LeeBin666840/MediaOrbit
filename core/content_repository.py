"""统一内容仓库：保存跨平台内容、作者、评论和媒体附件。"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterable

from common.paths import OUTPUT_ROOT


DATASETS = {"content", "creator", "comment", "media"}


class ContentRepository:
    """使用同一个 SQLite 文件承载规范化数据，平台原始字段保留在 raw_json。"""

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
        conn.execute("PRAGMA foreign_keys=ON")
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
        schema = """
        CREATE TABLE IF NOT EXISTS content_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            remote_id TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            content_type TEXT NOT NULL DEFAULT '',
            source_url TEXT NOT NULL DEFAULT '',
            title TEXT NOT NULL DEFAULT '',
            description TEXT NOT NULL DEFAULT '',
            creator_remote_id TEXT NOT NULL DEFAULT '',
            creator_name TEXT NOT NULL DEFAULT '',
            cover_url TEXT NOT NULL DEFAULT '',
            published_ts INTEGER NOT NULL DEFAULT 0,
            keyword TEXT NOT NULL DEFAULT '',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            raw_json TEXT NOT NULL DEFAULT '{}',
            created_ts REAL NOT NULL,
            updated_ts REAL NOT NULL,
            UNIQUE(platform, remote_id)
        );
        CREATE TABLE IF NOT EXISTS creators (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            remote_id TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            name TEXT NOT NULL DEFAULT '',
            profile_url TEXT NOT NULL DEFAULT '',
            avatar_url TEXT NOT NULL DEFAULT '',
            bio TEXT NOT NULL DEFAULT '',
            metrics_json TEXT NOT NULL DEFAULT '{}',
            raw_json TEXT NOT NULL DEFAULT '{}',
            created_ts REAL NOT NULL,
            updated_ts REAL NOT NULL,
            UNIQUE(platform, remote_id)
        );
        CREATE TABLE IF NOT EXISTS comments (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            remote_id TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            content_remote_id TEXT NOT NULL DEFAULT '',
            parent_remote_id TEXT NOT NULL DEFAULT '',
            creator_remote_id TEXT NOT NULL DEFAULT '',
            creator_name TEXT NOT NULL DEFAULT '',
            text TEXT NOT NULL DEFAULT '',
            like_count INTEGER NOT NULL DEFAULT 0,
            sub_comment_count INTEGER NOT NULL DEFAULT 0,
            published_ts INTEGER NOT NULL DEFAULT 0,
            ip_location TEXT NOT NULL DEFAULT '',
            raw_json TEXT NOT NULL DEFAULT '{}',
            created_ts REAL NOT NULL,
            updated_ts REAL NOT NULL,
            UNIQUE(platform, remote_id)
        );
        CREATE TABLE IF NOT EXISTS media_assets (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            platform TEXT NOT NULL,
            remote_id TEXT NOT NULL,
            task_id TEXT NOT NULL DEFAULT '',
            content_remote_id TEXT NOT NULL DEFAULT '',
            media_type TEXT NOT NULL DEFAULT '',
            remote_url TEXT NOT NULL DEFAULT '',
            local_path TEXT NOT NULL DEFAULT '',
            width INTEGER NOT NULL DEFAULT 0,
            height INTEGER NOT NULL DEFAULT 0,
            duration REAL NOT NULL DEFAULT 0,
            raw_json TEXT NOT NULL DEFAULT '{}',
            created_ts REAL NOT NULL,
            updated_ts REAL NOT NULL,
            UNIQUE(platform, remote_id)
        );
        CREATE INDEX IF NOT EXISTS idx_content_task ON content_items(task_id);
        CREATE INDEX IF NOT EXISTS idx_content_platform ON content_items(platform);
        CREATE INDEX IF NOT EXISTS idx_creator_task ON creators(task_id);
        CREATE INDEX IF NOT EXISTS idx_comment_task ON comments(task_id);
        CREATE INDEX IF NOT EXISTS idx_comment_content ON comments(platform, content_remote_id);
        CREATE INDEX IF NOT EXISTS idx_comment_parent ON comments(platform, parent_remote_id);
        CREATE INDEX IF NOT EXISTS idx_media_task ON media_assets(task_id);
        """
        with self._lock, self._connection() as conn:
            conn.executescript(schema)

    @staticmethod
    def _json(value: Any) -> str:
        return json.dumps(value or {}, ensure_ascii=False, default=str)

    @staticmethod
    def _integer(value: Any) -> int:
        try:
            return int(float(value or 0))
        except (TypeError, ValueError):
            return 0

    def upsert_content(self, record: dict[str, Any]) -> bool:
        now = time.time()
        values = (
            record["platform"], str(record["remote_id"]), record.get("task_id", ""),
            record.get("content_type", ""), record.get("source_url", ""),
            record.get("title", ""), record.get("description", ""),
            str(record.get("creator_remote_id", "")), record.get("creator_name", ""),
            record.get("cover_url", ""), self._integer(record.get("published_ts")),
            record.get("keyword", ""), self._json(record.get("metrics")),
            self._json(record.get("raw")), now, now,
        )
        return self._upsert("content_items", (
            "platform", "remote_id", "task_id", "content_type", "source_url", "title",
            "description", "creator_remote_id", "creator_name", "cover_url", "published_ts",
            "keyword", "metrics_json", "raw_json", "created_ts", "updated_ts",
        ), values)

    def upsert_creator(self, record: dict[str, Any]) -> bool:
        now = time.time()
        values = (
            record["platform"], str(record["remote_id"]), record.get("task_id", ""),
            record.get("name", ""), record.get("profile_url", ""), record.get("avatar_url", ""),
            record.get("bio", ""), self._json(record.get("metrics")),
            self._json(record.get("raw")), now, now,
        )
        return self._upsert("creators", (
            "platform", "remote_id", "task_id", "name", "profile_url", "avatar_url", "bio",
            "metrics_json", "raw_json", "created_ts", "updated_ts",
        ), values)

    def upsert_comment(self, record: dict[str, Any]) -> bool:
        now = time.time()
        values = (
            record["platform"], str(record["remote_id"]), record.get("task_id", ""),
            str(record.get("content_remote_id", "")), str(record.get("parent_remote_id", "")),
            str(record.get("creator_remote_id", "")), record.get("creator_name", ""),
            record.get("text", ""), self._integer(record.get("like_count")),
            self._integer(record.get("sub_comment_count")),
            self._integer(record.get("published_ts")), record.get("ip_location", ""),
            self._json(record.get("raw")), now, now,
        )
        return self._upsert("comments", (
            "platform", "remote_id", "task_id", "content_remote_id", "parent_remote_id",
            "creator_remote_id", "creator_name", "text", "like_count", "sub_comment_count",
            "published_ts", "ip_location", "raw_json", "created_ts", "updated_ts",
        ), values)

    def upsert_media(self, record: dict[str, Any]) -> bool:
        now = time.time()
        values = (
            record["platform"], str(record["remote_id"]), record.get("task_id", ""),
            str(record.get("content_remote_id", "")), record.get("media_type", ""),
            record.get("remote_url", ""), record.get("local_path", ""),
            self._integer(record.get("width")), self._integer(record.get("height")),
            float(record.get("duration") or 0), self._json(record.get("raw")), now, now,
        )
        return self._upsert("media_assets", (
            "platform", "remote_id", "task_id", "content_remote_id", "media_type", "remote_url",
            "local_path", "width", "height", "duration", "raw_json", "created_ts", "updated_ts",
        ), values)

    def _upsert(self, table: str, columns: tuple[str, ...], values: tuple[Any, ...]) -> bool:
        placeholders = ",".join("?" for _ in columns)
        updates = ",".join(
            f"{column}=excluded.{column}" for column in columns
            if column not in {"platform", "remote_id", "created_ts"}
        )
        sql = (
            f"INSERT INTO {table} ({','.join(columns)}) VALUES ({placeholders}) "
            f"ON CONFLICT(platform, remote_id) DO UPDATE SET {updates}"
        )
        with self._lock, self._connection() as conn:
            before = conn.total_changes
            conn.execute(sql, values)
            changed = conn.total_changes > before
        if changed:
            from common.record_events import record_saved
            dataset = {"content_items": "content", "creators": "creator",
                       "comments": "comment", "media_assets": "media"}[table]
            record_saved(dataset, dict(zip(columns, values)))
        return changed

    def upsert_many(self, dataset: str, records: Iterable[dict[str, Any]]) -> int:
        method = {
            "content": self.upsert_content,
            "creator": self.upsert_creator,
            "comment": self.upsert_comment,
            "media": self.upsert_media,
        }.get(dataset)
        if method is None:
            raise ValueError(f"未知数据集: {dataset}")
        return sum(1 for record in records if method(record))

    def list(self, dataset: str, *, platform: str = "", task_id: str = "",
             keyword: str = "", page: int = 1, page_size: int = 20) -> dict[str, Any]:
        table = {
            "content": "content_items", "creator": "creators",
            "comment": "comments", "media": "media_assets",
        }.get(dataset)
        if table is None:
            raise ValueError(f"未知数据集: {dataset}")
        where, params = [], []
        if platform:
            where.append("platform = ?")
            params.append(platform)
        if task_id:
            where.append("task_id = ?")
            params.append(task_id)
        if keyword:
            searchable = {
                "content": "(title LIKE ? OR description LIKE ? OR keyword LIKE ?)",
                "creator": "(name LIKE ? OR bio LIKE ?)",
                "comment": "(text LIKE ? OR creator_name LIKE ?)",
                "media": "(remote_url LIKE ? OR local_path LIKE ?)",
            }[dataset]
            where.append(searchable)
            like = f"%{keyword}%"
            params.extend([like] * searchable.count("?"))
        clause = " WHERE " + " AND ".join(where) if where else ""
        offset = (page - 1) * page_size
        with self._lock, self._connection() as conn:
            total = conn.execute(f"SELECT COUNT(*) FROM {table}{clause}", params).fetchone()[0]
            rows = conn.execute(
                f"SELECT * FROM {table}{clause} ORDER BY updated_ts DESC, id DESC LIMIT ? OFFSET ?",
                [*params, page_size, offset],
            ).fetchall()
        items = []
        for row in rows:
            item = dict(row)
            for key in ("metrics_json", "raw_json"):
                if key in item:
                    try:
                        item[key.removesuffix("_json")] = json.loads(item.pop(key) or "{}")
                    except json.JSONDecodeError:
                        item[key.removesuffix("_json")] = {}
            items.append(item)
        return {
            "data": items, "total": total, "page": page, "page_size": page_size,
            "total_pages": (total + page_size - 1) // page_size or 1,
        }

    def stats(self, platform: str = "", task_id: str = "") -> dict[str, int]:
        where, params = [], []
        if platform:
            where.append("platform = ?")
            params.append(platform)
        if task_id:
            where.append("task_id = ?")
            params.append(task_id)
        clause = " WHERE " + " AND ".join(where) if where else ""
        tables = {
            "content": "content_items", "creator": "creators",
            "comment": "comments", "media": "media_assets",
        }
        with self._lock, self._connection() as conn:
            return {
                name: conn.execute(f"SELECT COUNT(*) FROM {table}{clause}", params).fetchone()[0]
                for name, table in tables.items()
            }
