"""
core.indexing
整合现有爬虫的公共 helper:

1. get_browser(platform) — 按平台懒加载 DrissionPage 实例(每平台独立 user_data_dir,
   解决 xhs / tiktok 登录态冲突)。
2. capture_logs(emit_log, modules) — 上下文管理器,把指定 loguru 模块的日志临时导到
   emit_log 推 SSE(tiktok/ins 不接受 emit_log 参数,靠这个接管)。
3. index_files(...) — 扫描爬虫实际落盘目录,把文件登记进统一 _index.jsonl,
   供展示页/导出/下载使用(原爬虫只写文件不写索引)。
"""
import os
import json
import threading
import contextlib
from typing import Optional, Callable, Iterable

from loguru import logger
from common.paths import BROWSER_DATA_ROOT as BROWSER_DATA_PATH
from common.paths import OUTPUT_ROOT

# 项目根(core 的上一级)
BASE_DIR = str(OUTPUT_ROOT.parent)
OUTPUT_DIR = str(OUTPUT_ROOT)
BROWSER_DATA_ROOT = str(BROWSER_DATA_PATH)

# 每个平台对应的持久化 user_data_dir。统一放在 output 下，但不进入媒体索引。
BROWSER_DATA_DIR = {
    "xhs": os.path.join(BROWSER_DATA_ROOT, "xiaohongshu"),
    "xhs_cookie": os.path.join(BROWSER_DATA_ROOT, "xiaohongshu_cookie"),
    "tiktok": os.path.join(BROWSER_DATA_ROOT, "tiktok"),
    "tiktok_cookie": os.path.join(BROWSER_DATA_ROOT, "tiktok_cookie"),
    "youtube": os.path.join(BROWSER_DATA_ROOT, "youtube"),
    "douyin": os.path.join(BROWSER_DATA_ROOT, "douyin"),
    "facebook": os.path.join(BROWSER_DATA_ROOT, "facebook"),
    "channels": os.path.join(BROWSER_DATA_ROOT, "channels"),
}

# DrissionPage 默认连接 127.0.0.1:9222。若只区分 user_data_dir 而不区分端口，
# 多个平台仍会连接到同一个 Chromium 进程；任一脚本 quit() 都会让其它平台断线。
BROWSER_DEBUG_PORT = {
    "xhs": 9222,
    "xhs_cookie": 9227,
    "tiktok": 9223,
    "tiktok_cookie": 9228,
    "youtube": 9224,
    "douyin": 9225,
    "facebook": 9226,
    "channels": 9236,
}

BROWSER_PROXY = {
    # TikTok 在当前项目中下载阶段原本就依赖 7890；浏览器也必须使用同一出口，
    # 否则主页 HTML 与后续媒体请求来自不同地区，容易得到空壳页面。
    "tiktok": os.getenv("TIKTOK_PROXY", "http://127.0.0.1:7890").strip(),
    "tiktok_cookie": os.getenv("TIKTOK_PROXY", "http://127.0.0.1:7890").strip(),
    "youtube": os.getenv("YOUTUBE_PROXY", "http://127.0.0.1:7890").strip(),
    "facebook": os.getenv("FACEBOOK_PROXY", "http://127.0.0.1:7890").strip(),
}

_BROWSERS: dict = {}           # platform -> ChromiumPage
_BROWSER_LOCK = threading.Lock()


def get_browser(platform: str):
    """懒加载某平台的 ChromiumPage 实例。无浏览器需求的平台返回 None。"""
    if platform not in BROWSER_DATA_DIR:
        return None
    with _BROWSER_LOCK:
        browser = _BROWSERS.get(platform)
        if browser is not None:
            try:
                if browser.states.is_alive:
                    return browser
            except Exception as error:
                logger.warning(f"[{platform}] 浏览器健康检查失败，将自动重建: {error}")
            _BROWSERS.pop(platform, None)
            logger.warning(f"[{platform}] 浏览器连接已失效，正在自动重建...")

        if platform not in _BROWSERS:
            from DrissionPage import ChromiumPage, ChromiumOptions
            data_dir = BROWSER_DATA_DIR[platform]
            debug_port = BROWSER_DEBUG_PORT[platform]
            logger.info(
                f"[{platform}] 正在启动 Chromium "
                f"(port: {debug_port}, user_data: {data_dir}) ..."
            )
            co = ChromiumOptions()
            co.set_local_port(debug_port)
            co.set_user_data_path(data_dir)
            proxy = BROWSER_PROXY.get(platform, "")
            if proxy and proxy.lower() != "direct":
                co.set_proxy(proxy)
            co.set_load_mode("eager")
            co.set_timeouts(base=10, page_load=25, script=20)
            _BROWSERS[platform] = ChromiumPage(co)
            status = (
                "等待导入本机 Cookie"
                if platform in {"xhs_cookie", "tiktok_cookie"}
                else "若未登录请在弹窗扫码"
            )
            logger.info(f"[{platform}] ✅ 浏览器就绪({status})")
        return _BROWSERS[platform]


# loguru sink 重入保护。capture_logs 的 sink 会回调 emit_log,而 emit_log 内部又调
# logger.xxx → loguru 不可重入,会抛 RuntimeError(deadlock avoided) 并丢弃该条。
# 用线程局部标志:sink 内置位,emit_log 据此跳过 logger 落盘(此时日志已由 loguru 其他
# handler 输出,跳过仅去重,无信息损失)。线程隔离,不影响其他线程的 emit_log。
_IN_SINK = threading.local()


def in_loguru_sink() -> bool:
    """当前线程是否正处在 capture_logs 的 sink 调用栈内(供 emit_log 避开 loguru 重入)。"""
    return getattr(_IN_SINK, "flag", False)


@contextlib.contextmanager
def capture_logs(emit_log: Callable[[str, str], None], modules: Iterable[str]):
    """
    临时把指定 loguru 模块的日志导到 emit_log(level, msg) 推 SSE。
    filter 只放行 modules 里的模块名,避免捕获 core 自身日志造成递归。
    注意:emit_log 内部若再调 logger 会触发 loguru 重入死锁,故 sink 内置 _IN_SINK 标志,
    emit_log 据此跳过 logger 落盘(见 core.app.emit_log)。
    """
    module_set = set(modules)

    def sink(message):
        record = message.record
        if record["name"] not in module_set:
            return
        level = record["level"].name
        level = level if level in ("INFO", "WARNING", "ERROR") else "INFO"
        _IN_SINK.flag = True
        try:
            emit_log(level, record["message"])
        finally:
            _IN_SINK.flag = False

    handler_id = logger.add(sink, level="INFO", format="{message}")
    try:
        yield
    finally:
        logger.remove(handler_id)


def _safe_name(name: str) -> str:
    import re
    return re.sub(r'[\\/*?:"<>|]', "_", name)[:30] or "item"


def media_snapshot(directory):
    """Identify pre-existing files even if the downloader preserves source mtimes."""
    if not directory or not os.path.isdir(directory):
        return {}
    result = {}
    with os.scandir(directory) as entries:
        for entry in entries:
            try:
                if entry.is_file():
                    stat = entry.stat()
                    result[entry.name] = (stat.st_size, stat.st_mtime_ns, stat.st_ino)
            except FileNotFoundError:
                continue
    return result


def index_files(platform: str, item_dir: str, web_dir: str,
                task_id: str, keyword: str, emit_log: Optional[Callable] = None,
                source_url: str = "", *, before=None, filenames=None) -> int:
    """
    扫描 item_dir 下的媒体文件,逐个登记进 output/<platform>/_index.jsonl。
    返回登记条数。文件本身已由爬虫写好,这里只补索引(不重写文件)。
    """
    if not os.path.isdir(item_dir):
        if emit_log:
            emit_log("WARNING", f"索引扫描:目录不存在 {item_dir}")
        return 0

    index_path = os.path.join(OUTPUT_DIR, platform, "_index.jsonl")
    os.makedirs(os.path.dirname(index_path), exist_ok=True)

    media_exts = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".mp4", ".mov", ".avif", ".webm", ".mkv", ".m4a", ".mp3", ".opus", ".ogg", ".wav", ".flac", ".aac"}
    count = 0
    media_repository = None
    try:
        from core.content_repository import ContentRepository
        media_repository = ContentRepository()
    except Exception as exc:
        if emit_log:
            emit_log("WARNING", f"统一媒体表初始化失败: {exc}")
    with _INDEX_LOCK:
        with open(index_path, "a", encoding="utf-8") as f:
            snapshot = media_snapshot(item_dir)
            for fname in sorted(snapshot):
                if filenames is not None and fname not in filenames:
                    continue
                if not snapshot[fname][0] or (before is not None and before.get(fname) == snapshot[fname]):
                    continue
                if fname.startswith("_"):
                    continue
                ext = os.path.splitext(fname)[1].lower()
                if ext not in media_exts:
                    continue
                fpath = os.path.join(item_dir, fname)
                if not os.path.isfile(fpath):
                    continue
                record = {
                    "source": platform,
                    "sourceId": f"{task_id}_{fname}",      # 带 task_id 前缀,避免跨任务重名去重
                    "sourceUrl": source_url,
                    "title": fname,
                    "task_id": task_id,
                    "keyword": keyword,
                    "ts": int(os.path.getmtime(fpath)),
                    "localPath": fpath,
                    "previewUrl": f"/outputs/{web_dir}/{fname}",
                }
                f.write(json.dumps(record, ensure_ascii=False) + "\n")
                # 第二阶段统一媒体表；JSONL 继续保留，兼容旧展示和 ZIP 下载。
                media_registered = False
                try:
                    if media_repository is not None:
                        media_registered = media_repository.upsert_media({
                            "platform": platform,
                            "remote_id": record["sourceId"],
                            "task_id": task_id,
                            "media_type": ext.lstrip("."),
                            "remote_url": source_url,
                            "local_path": fpath,
                            "raw": record,
                        })
                except Exception as exc:
                    if emit_log:
                        emit_log("WARNING", f"统一媒体表登记失败: {exc}")
                if not media_registered:
                    from common.record_events import record_saved
                    record_saved("file", record)
                count += 1
    if emit_log and count:
        emit_log("INFO", f"已登记 {count} 个文件到展示索引")
    return count


_INDEX_LOCK = threading.Lock()
