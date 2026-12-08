"""Loguru console/file output and allowlisted, committed-record details for CLI."""
from collections import Counter
from contextlib import contextmanager
import json
import logging
import re
import sys
import threading

from loguru import logger

from common.record_events import observe_records


@contextmanager
def task_logging(path, clean):
    from core.indexing import in_loguru_sink

    def sanitize(record):
        record["message"] = clean(record["message"])
        # Do not dump stack locals/HTTP headers containing credentials.
        record["exception"] = None
        return True

    class Intercept(logging.Handler):
        def emit(self, record):
            if in_loguru_sink():
                return
            message = record.getMessage()
            if record.exc_info and record.exc_info[1]:
                message += f" | {type(record.exc_info[1]).__name__}: {record.exc_info[1]}"
            try:
                level = logger.level(record.levelname).name
            except ValueError:
                level = record.levelno
            logger.log(level, clean(message))

    # Replace Loguru's initial stderr sink to avoid duplicate unredacted messages.
    # Other user-installed sinks are not removed.
    try:
        logger.remove(0)
    except ValueError:
        pass
    console = logger.add(sys.stderr, level="INFO", filter=sanitize, backtrace=False, diagnose=False,
                         format="<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | <level>{level: <7}</level> | <level>{message}</level>")
    file_sink = logger.add(str(path), level="DEBUG", encoding="utf-8", filter=sanitize,
                           backtrace=False, diagnose=False,
                           format="{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <7} | {message}")
    root = logging.getLogger()
    old_handlers, old_level = root.handlers[:], root.level
    root.handlers = [Intercept()]
    root.setLevel(logging.INFO)

    def emit(level, message):
        # capture_logs() already forwards source Loguru events to our two sinks.
        # Re-logging from its callback would deadlock and duplicate the message.
        if not in_loguru_sink():
            logger.log(level.upper(), clean(message))

    try:
        yield emit
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)
        logger.remove(file_sink)
        logger.remove(console)


class RecordDetails:
    """Print public normalized fields only, never an entire upstream/raw record."""
    def __init__(self, emit, clean):
        self.emit, self.clean = emit, clean
        self.counts = Counter()
        self._seen = set()
        self._content_urls = {}
        self._lock = threading.RLock()

    def _text(self, value):
        text = self.clean(value)
        text = re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", text)
        text = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", text)
        text = text.replace("\r", "\\r").replace("\n", "\\n")
        return text[:3000] + "…（日志截取前 3000 字符）" if len(text) > 3000 else text

    def __call__(self, dataset, record):
        with self._lock:
            self._log(dataset, record)

    def _log(self, dataset, row):
        platform = str(row.get("platform") or row.get("source") or "")
        remote_id = str(row.get("remote_id") or row.get("sourceId") or "")
        fields = [("ID", remote_id)]
        names = {"content": "内容已入库", "creator": "作者已入库", "comment": "评论已入库",
                 "media": "媒体已登记", "file": "文件已登记"}
        if dataset == "content":
            fields += [("标题", row.get("title") or "未提供"), ("正文/简介", row.get("description")),
                       ("原文链接", row.get("source_url") or "未提供"),
                       ("作者", row.get("creator_name")), ("作者 ID", row.get("creator_remote_id")),
                       ("类型", row.get("content_type")), ("发布时间（Unix 秒）", row.get("published_ts"))]
            if row.get("source_url"):
                self._content_urls[(platform, remote_id)] = row["source_url"]
        elif dataset == "creator":
            fields += [("作者", row.get("name") or "未提供"), ("主页链接", row.get("profile_url") or "未提供"),
                       ("简介", row.get("bio"))]
        elif dataset == "comment":
            parent = str(row.get("content_remote_id") or "")
            fields += [("评论内容", row.get("text") or "未提供"), ("评论作者", row.get("creator_name")),
                       ("所属内容 ID", parent), ("所属原文链接", self._content_urls.get((platform, parent))),
                       ("父评论 ID", row.get("parent_remote_id")), ("点赞", row.get("like_count", 0)),
                       ("回复数", row.get("sub_comment_count", 0))]
        elif dataset in {"media", "file"}:
            raw = row.get("raw_json", "{}")
            try:
                raw = json.loads(raw) if isinstance(raw, str) else raw
            except (TypeError, ValueError):
                raw = {}
            raw = raw if isinstance(raw, dict) else {}
            local = row.get("local_path") or row.get("localPath")
            remote = row.get("remote_url") or row.get("sourceUrl") or "未提供"
            link_label = "远程链接"
            if platform == "twitter" and row.get("media_type") in {"video", "gif", "animated_gif"}:
                if raw.get("video_url"):
                    link_label, remote = "视频链接（MP4）", raw["video_url"]
                elif "video_url" in raw:
                    link_label, remote = "封面链接", raw.get("cover_url") or remote
                    fields.append(("视频链接", "接口未返回可用 MP4 地址"))
                fields.append(("所属帖子链接", self._content_urls.get((platform, str(row.get("content_remote_id") or "")))))
            fields += [("标题/文件名", row.get("title") or raw.get("title") or "未提供"),
                       ("所属内容 ID", row.get("content_remote_id")),
                       ("媒体类型", row.get("media_type")),
                       (link_label, remote),
                       ("本地路径", local or "未下载，仅记录远程信息"),
                       ("宽度", row.get("width")), ("高度", row.get("height")), ("时长（秒）", row.get("duration"))]
        else:
            return
        metrics = row.get("metrics_json", "{}")
        try:
            metrics = json.loads(metrics) if isinstance(metrics, str) else metrics
        except (TypeError, ValueError):
            metrics = {}
        # Numeric metrics only; no arbitrary nested data or request credentials.
        if isinstance(metrics, dict):
            metrics = {key: value for key, value in metrics.items() if isinstance(value, (int, float)) and not isinstance(value, bool)}
            if metrics:
                fields.append(("指标（来源字段）", json.dumps(metrics, ensure_ascii=False)))
        lines = [f"    {label}：{self._text(value)}" for label, value in fields if value is not None and value != ""]
        signature = (dataset, platform, remote_id, tuple(lines))
        if signature in self._seen:
            return
        self._seen.add(signature)
        self.counts[dataset] += 1
        self.emit("SUCCESS", f"[{platform}] {names[dataset]} #{self.counts[dataset]}\n" + "\n".join(lines))


@contextmanager
def detailed_records(task_id, emit, clean):
    details = RecordDetails(emit, clean)
    with observe_records(task_id, details):
        yield details
