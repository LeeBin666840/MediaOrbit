"""Detailed output is based on committed fixture data; no upstream requests."""
from contextlib import contextmanager, redirect_stderr
import io
import logging
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from loguru import logger

from common.record_events import observe_records, record_saved
from core.content_repository import ContentRepository
from core.indexing import capture_logs
from core.sinks import FolderSink
from social_media.runtime_logging import detailed_records, task_logging
from social_media.standalone import redactor


class DetailLoggingTests(unittest.TestCase):
    def test_x_video_link_is_explicit_and_cover_is_not_video(self):
        from social_media.runtime_logging import RecordDetails
        messages = []
        details = RecordDetails(lambda level, message: messages.append(message), redactor())
        details("content", {"platform": "twitter", "remote_id": "123", "source_url": "https://x.com/demo/status/123"})
        details("media", {"platform": "twitter", "remote_id": "m1", "content_remote_id": "123", "media_type": "video",
                          "raw_json": {"video_url": "https://video.example/high.mp4", "cover_url": "https://img.example/cover.jpg"}})
        self.assertIn("视频链接（MP4）：https://video.example/high.mp4", messages[-1])
        self.assertIn("所属帖子链接：https://x.com/demo/status/123", messages[-1])
        details("media", {"platform": "twitter", "remote_id": "m2", "media_type": "video",
                          "raw_json": {"video_url": "", "cover_url": "https://img.example/cover.jpg"}})
        self.assertIn("封面链接：https://img.example/cover.jpg", messages[-1])
        self.assertIn("接口未返回可用 MP4 地址", messages[-1])
        self.assertNotIn("视频链接（MP4）", messages[-1])

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.repo = ContentRepository(self.root / "records.db")

    def test_real_commits_emit_title_url_author_comment_and_media(self):
        console = io.StringIO()
        path = self.root / "task.log"
        clean = redactor()
        with redirect_stderr(console), task_logging(path, clean) as emit, detailed_records("job", emit, clean) as details:
            item = {"platform": "twitter", "remote_id": "123", "task_id": "job", "title": "示例标题 {braces}",
                    "description": "完整正文", "creator_name": "作者A", "source_url": "https://x.com/example/status/123",
                    "metrics": {"like_count": 7}, "raw": {"auth_token": "PRIVATE_RAW_VALUE"}}
            self.repo.upsert_content(item)
            self.repo.upsert_content(item)  # Same result is printed once, not once per upsert.
            self.repo.upsert_creator({"platform": "twitter", "remote_id": "456", "task_id": "job", "name": "作者A", "profile_url": "https://x.com/example"})
            self.repo.upsert_comment({"platform": "twitter", "remote_id": "789", "task_id": "job", "content_remote_id": "123", "text": "公开评论", "creator_name": "评论者"})
            self.repo.upsert_media({"platform": "twitter", "remote_id": "m1", "task_id": "job", "content_remote_id": "123", "remote_url": "https://cdn.example/video.mp4?token=PRIVATE_SIGN"})
            self.repo.upsert_media({"platform": "twitter", "remote_id": "m2", "task_id": "job", "local_path": str(self.root / "video.mp4")})
            self.assertEqual(dict(details.counts), {"content": 1, "creator": 1, "comment": 1, "media": 2})
        text = path.read_text(encoding="utf-8")
        for value in ("SUCCESS", "示例标题 {braces}", "完整正文", "作者A", "公开评论", "https://x.com/example/status/123", "未下载，仅记录远程信息", "video.mp4", '"like_count": 7'):
            self.assertIn(value, text)
            self.assertIn(value, console.getvalue())
        self.assertNotIn("PRIVATE_RAW_VALUE", text)
        self.assertNotIn("PRIVATE_SIGN", text)
        self.assertEqual(text.count("内容已入库"), 1)
        self.assertNotIn("\x1b", text)

    def test_task_isolation_worker_thread_and_listener_cleanup(self):
        rows = []
        with observe_records("job", lambda dataset, row: rows.append((dataset, row))):
            thread = threading.Thread(target=record_saved, args=("content", {"task_id": "job"}))
            thread.start()
            thread.join(timeout=3)
            record_saved("content", {"task_id": "other"})
        record_saved("content", {"task_id": "job"})
        self.assertEqual(len(rows), 1)

    def test_listener_runs_after_commit_and_cannot_break_saved_data(self):
        counts = []
        def listener(dataset, row):
            counts.append(self.repo.list("content", task_id="job")["total"])
            raise ValueError("listener fixture")
        with observe_records("job", listener), self.assertLogs("common.record_events", level="WARNING"):
            self.assertTrue(self.repo.upsert_content({"platform": "twitter", "remote_id": "1", "task_id": "job"}))
        self.assertEqual(counts, [1])

    def test_commit_failure_does_not_print_success(self):
        rows = []
        @contextmanager
        def failed_commit():
            conn = self.repo._connect()
            try:
                yield conn
                raise RuntimeError("commit fixture failure")
            finally:
                conn.rollback()
                conn.close()
        with observe_records("job", lambda *args: rows.append(args)), patch.object(self.repo, "_connection", failed_commit):
            with self.assertRaises(RuntimeError):
                self.repo.upsert_content({"platform": "twitter", "remote_id": "1", "task_id": "job"})
        self.assertEqual(rows, [])

    def test_jsonl_sink_emits_only_after_write(self):
        rows = []
        sink = FolderSink("demo", str(self.root / "files"), str(self.root / "index.jsonl"), "demo/files")
        with observe_records("job", lambda kind, row: rows.append((kind, row))):
            record = {"source": "demo", "sourceId": "1", "task_id": "job", "filename": "example.txt", "_content": b"fixture", "title": "文件标题"}
            self.assertTrue(sink.save(record))
            self.assertFalse(sink.save(record))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][0], "file")
        self.assertTrue(Path(rows[0][1]["localPath"]).exists())

    def test_standard_logging_and_capture_forward_once_without_deadlock(self):
        path = self.root / "intercept.log"
        console = io.StringIO()
        root = logging.getLogger()
        old_handlers, old_level = root.handlers[:], root.level
        with redirect_stderr(console), task_logging(path, redactor()) as emit:
            logging.getLogger("fixture").info("title=%s url=%s", "标准日志", "https://example.com/a")
            with capture_logs(emit, [__name__]):
                logger.info("direct-loguru-fixture")
            emit("INFO", "ctx-emit-fixture")
            logger.debug("file-only-debug-fixture")
            logger.info('auth_token=PRIVATE_AUTH; ct0=PRIVATE_CT0; token=PRIVATE_TOKEN')
        text = path.read_text(encoding="utf-8")
        for value in ("标准日志", "direct-loguru-fixture", "ctx-emit-fixture"):
            self.assertEqual(text.count(value), 1)
        self.assertIn("file-only-debug-fixture", text)
        self.assertNotIn("file-only-debug-fixture", console.getvalue())
        for value in ("PRIVATE_AUTH", "PRIVATE_CT0", "PRIVATE_TOKEN"):
            self.assertNotIn(value, text)
            self.assertNotIn(value, console.getvalue())
        self.assertEqual(root.handlers, old_handlers)
        self.assertEqual(root.level, old_level)


if __name__ == "__main__":
    unittest.main()
