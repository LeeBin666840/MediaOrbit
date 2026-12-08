"""
core.app
统一 FastAPI 控制台。整合 xhs/ins/tiktok 等现有爬虫(经 adapter 接入),每平台一个独立前端页。

直接运行默认端口 :9000。统一取代各平台目录中保留的兼容控制台。

任务状态使用 SQLite 持久化；TikTok API 使用隔离子进程加载固定版本 SDK。
其它浏览器路线按平台懒加载 DrissionPage（每平台独立 user_data_dir）。
"""
import os
import re
import csv
import io
import json
import sys
import time
import queue
import socket
import shutil
import zipfile
import asyncio
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import date

# 允许直接以脚本方式运行（python core/app.py 或 core/ 目录内 python app.py）
if __package__ in {None, ""}:
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi import FastAPI, Request, BackgroundTasks, Query, HTTPException
from fastapi.responses import HTMLResponse, StreamingResponse, FileResponse, JSONResponse, Response
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from loguru import logger

# 触发 source 注册(demo/xhs/tiktok/ins)
import core.sources  # noqa: F401
from core.base import CrawlerContext, TaskInfo
from core.registry import SOURCE_FACTORY, get_crawler, list_sources
from core.indexing import OUTPUT_DIR, get_browser, in_loguru_sink
from core.executor import PlatformExecutor
from core.task_repository import TaskRepository
from core.content_repository import ContentRepository, DATASETS
from core.twitter_publish import create_router as create_twitter_publish_router
from core.twitter_trends import create_router as create_twitter_trends_router
from core.universal_downloader import create_universal_router
from core.account_health import create_health_router

TEMPLATES_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
os.makedirs(OUTPUT_DIR, exist_ok=True)


class PublicOutputFiles(StaticFiles):
    """只公开媒体产物，禁止通过 HTTP 读取登录资料和 SQLite 状态库。"""

    async def get_response(self, path: str, scope):
        normalized = path.replace("\\", "/").lstrip("/")
        private_roots = (".browser_data", "state")
        if any(normalized == root or normalized.startswith(root + "/") for root in private_roots):
            return Response(status_code=404)
        return await super().get_response(path, scope)


class FreshStaticFiles(StaticFiles):
    """本地控制台静态资源始终校验，避免新模板误用浏览器中的旧 CSS/JS。"""

    async def get_response(self, path: str, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


def _static_asset_version() -> str:
    """将资源修改时间写入 URL；内容更新后浏览器会请求一个全新的地址。"""
    assets = ("app.css", "portal.css", "universe.js", "twitter_publish.js", "twitter_trends.js", "twitter_trends.css")
    mtimes = []
    for filename in assets:
        asset_path = os.path.join(STATIC_DIR, filename)
        if os.path.isfile(asset_path):
            mtimes.append(os.stat(asset_path).st_mtime_ns)
    return str(max(mtimes, default=time.time_ns()))

# ================= 1. App 实例化(浏览器懒加载,不在 lifespan 预建) =================
@asynccontextmanager
async def lifespan(app: FastAPI):
    # 浏览器按平台懒加载(get_browser),启动时不预建,避免无浏览器任务也弹窗
    health_svc = globals().get("ACCOUNT_HEALTH_SERVICE")
    if health_svc is not None and not os.getenv("DISABLE_BACKGROUND_KEEPALIVE"):
        health_svc.start_background_keepalive()
    try:
        yield
    finally:
        if health_svc is not None:
            health_svc.stop_background_keepalive()
        executor = globals().get("PLATFORM_EXECUTOR")
        if executor is not None:
            executor.shutdown(wait=False)


class _DynamicAssetVersion:
    def __str__(self) -> str:
        return _static_asset_version()


app = FastAPI(lifespan=lifespan)
templates = Jinja2Templates(directory=TEMPLATES_DIR)
templates.env.globals["asset_version"] = _DynamicAssetVersion()
app.mount("/outputs", PublicOutputFiles(directory=OUTPUT_DIR), name="outputs")
app.mount("/static", FreshStaticFiles(directory=STATIC_DIR), name="static")


# ================= 2. 按产生顺序推送的任务事件队列 =================
event_queue: "queue.Queue" = queue.Queue(maxsize=4000)
TASK_EVENT_CONTEXT = threading.local()


def _enqueue_event(event: dict) -> None:
    try:
        if event_queue.full():
            event_queue.get_nowait()
        event_queue.put_nowait(event)
    except (queue.Empty, queue.Full):
        pass


def emit_status(key: str, status: str, message: str = "", count: int = 0):
    _enqueue_event({
        "type": "status",
        "data": {
            "task_id": getattr(TASK_EVENT_CONTEXT, "task_id", ""),
            "url": key, "status": status, "message": message, "count": count,
        }
    })


def emit_log(level: str, msg: str):
    _enqueue_event({
        "type": "log",
        "data": {
            "task_id": getattr(TASK_EVENT_CONTEXT, "task_id", ""),
            "msg": f"[{level}] {msg}",
        },
    })
    # 经 capture_logs 接管的日志此时正处在 loguru sink 调用栈内,不能再调 logger
    # (loguru 不可重入,会抛 RuntimeError 死锁避免)。直接调用方(demo/core 自身)才落 loguru。
    if in_loguru_sink():
        return
    if level == "ERROR":
        logger.error(msg)
    elif level == "WARNING":
        logger.warning(msg)
    else:
        logger.info(msg)


# ================= 3. 任务生命周期(SQLite 持久化 + 内存热缓存) =================
TASK_REPOSITORY = TaskRepository()
CONTENT_REPOSITORY = ContentRepository()
PLATFORM_EXECUTOR = PlatformExecutor()
TWITTER_PUBLISH_ROUTER, TWITTER_PUBLICATIONS = create_twitter_publish_router(PLATFORM_EXECUTOR)
app.include_router(TWITTER_PUBLISH_ROUTER)
TWITTER_TRENDS_ROUTER, TWITTER_TRENDS = create_twitter_trends_router()
app.include_router(TWITTER_TRENDS_ROUTER)
UNIVERSAL_ROUTER, UNIVERSAL_DOWNLOADER = create_universal_router(CONTENT_REPOSITORY, emit_log)
app.include_router(UNIVERSAL_ROUTER)
HEALTH_ROUTER, ACCOUNT_HEALTH_SERVICE = create_health_router(emit_log)
app.include_router(HEALTH_ROUTER)
TASKS: dict[str, TaskInfo] = {task.task_id: task for task in TASK_REPOSITORY.list()}
TASKS_LOCK = threading.Lock()
EPHEMERAL_TASK_OPTIONS: dict[str, dict] = {}
EPHEMERAL_OPTIONS_LOCK = threading.Lock()
DOUYIN_WRITE_MODES = {"like", "favorite", "comment", "direct_message", "live_chat"}

# 进程退出后无法继续原线程，将遗留的活动任务标记为失败，避免永久显示“运行中”。
for _task in TASKS.values():
    if _task.status in {"pending", "running"}:
        _task.status = "failed"
        _task.message = "服务重启，原任务已中断"
        _task.end_ts = time.time()
        TASK_REPOSITORY.save(_task)


def _set_task(task: TaskInfo):
    with TASKS_LOCK:
        TASKS[task.task_id] = task
    TASK_REPOSITORY.save(task)


def _get_task(task_id: str) -> TaskInfo | None:
    with TASKS_LOCK:
        return TASKS.get(task_id)


def _drop_ephemeral_options(task_id: str) -> None:
    with EPHEMERAL_OPTIONS_LOCK:
        EPHEMERAL_TASK_OPTIONS.pop(task_id, None)


def _safe_name(name: str) -> str:
    return re.sub(r'[\\/*?:"<>|]', "_", name)[:30] or "item"


_SENSITIVE_OPTION_KEYS = {"cookie", "cookies", "authorization", "api_key", "apikey", "token", "password", "secret", "_xhs_private_urls"}


def _contains_sensitive_option(value) -> bool:
    if isinstance(value, dict):
        for key, child in value.items():
            normalized = str(key).lower().replace("-", "_")
            if normalized in _SENSITIVE_OPTION_KEYS or _contains_sensitive_option(child):
                return True
    elif isinstance(value, list):
        return any(_contains_sensitive_option(item) for item in value)
    return False


def _validate_weibo_options(options: dict) -> dict:
    allowed = {
        "search_type", "start_date", "end_date", "only_original",
        "download_images", "download_videos", "include_retweet_media",
    }
    unknown = set(options) - allowed
    if unknown:
        raise ValueError(f"微博任务包含未知选项: {', '.join(sorted(unknown))}")
    normalized = dict(options)
    search_type = str(normalized.get("search_type", "default") or "default")
    if search_type not in {"default", "real_time", "popular", "video"}:
        raise ValueError("微博搜索类型必须是综合、实时、热门或视频")
    normalized["search_type"] = search_type
    parsed_dates: dict[str, date] = {}
    for key, label in (("start_date", "开始日期"), ("end_date", "结束日期")):
        value = str(normalized.get(key, "") or "").strip()
        if value:
            try:
                parsed_dates[key] = date.fromisoformat(value)
            except ValueError as exc:
                raise ValueError(f"微博{label}格式必须为 YYYY-MM-DD") from exc
        normalized[key] = value
    if parsed_dates.get("start_date") and parsed_dates.get("end_date"):
        if parsed_dates["start_date"] > parsed_dates["end_date"]:
            raise ValueError("微博开始日期不能晚于结束日期")
    for key in ("only_original", "download_images", "download_videos", "include_retweet_media"):
        value = normalized.get(key, key == "include_retweet_media")
        if not isinstance(value, bool):
            raise ValueError(f"微博选项 {key} 必须是布尔值")
        normalized[key] = value
    return normalized


# ================= 4. 后台排队调度器 =================
class ScrapeRequest(BaseModel):
    platform: str = Field(..., description="平台标识: xhs/ins/tiktok/youtube/douyin/facebook/twitter/demo")
    inputs: list[str] | None = Field(default=None, description="统一输入列表")
    keywords: list[str] | None = Field(default=None, description="兼容旧页面的输入列表")
    mode: str | None = Field(default=None, description="平台声明的采集模式，例如 search/detail/creator/live")
    login_type: str | None = None
    include_comments: bool = False
    include_sub_comments: bool = False
    max_items: int = Field(default=50, ge=1, le=1000)
    options: dict = Field(default_factory=dict)


def batch_runner(task_id: str):
    task = _get_task(task_id)
    if task and task.platform == 'tiktok' and task.login_type in {'api_cookie', 'api_session'}:
        from common.paths import LOG_ROOT
        from social_media.runtime_logging import detailed_records
        log_dir = LOG_ROOT / 'platform' / 'tiktok'
        log_dir.mkdir(parents=True, exist_ok=True)
        log_path = log_dir / f'{_safe_name(task_id)}.log'
        sink = logger.add(str(log_path), encoding='utf-8', backtrace=False, diagnose=False,
                          filter=lambda record: record['extra'].get('tiktok_task_id') == task_id)
        try:
            with logger.contextualize(tiktok_task_id=task_id), detailed_records(task_id, emit_log, str):
                logger.info('TikTok API task {}，日志 {}', task_id, log_path)
                _run_batch_task(task_id)
        finally:
            logger.remove(sink)
        return
    _run_batch_task(task_id)


def _run_batch_task(task_id: str):
    """串行执行(防浏览器崩溃)。每平台按需懒加载浏览器,adapter 自治落盘+索引。"""
    task = _get_task(task_id)
    if task is None:
        return
    TASK_EVENT_CONTEXT.task_id = task_id
    platform = task.platform
    keywords = task.keywords
    max_items = task.max_items
    task.status = "running"
    task.start_ts = time.time()
    _set_task(task)

    try:
        crawler = get_crawler(platform)
        needs_browser = crawler.requires_browser(
            mode=task.mode, include_comments=task.include_comments
        )
        if platform == 'tiktok' and task.login_type in {'api_cookie', 'api_session'}:
            needs_browser = False
        cookie_browser_keys = {"xhs": "xhs_cookie", "tiktok": "tiktok_cookie"}
        browser_key = (
            cookie_browser_keys.get(platform, platform)
            if task.login_type == "configured_cookie"
            else platform
        )
        dp = get_browser(browser_key) if needs_browser else None
    except Exception as e:
        task.status = "failed"
        task.message = f"平台不可用: {e}"
        task.end_ts = time.time()
        _set_task(task)
        emit_log("ERROR", f"平台 {platform} 不可用: {e}")
        emit_status("ALL", "finished", f"平台不可用: {e}")
        _drop_ephemeral_options(task_id)
        del TASK_EVENT_CONTEXT.task_id
        return

    effective_options = dict(task.options)
    with EPHEMERAL_OPTIONS_LOCK:
        effective_options.update(EPHEMERAL_TASK_OPTIONS.get(task_id, {}))

    for kw in keywords:
        emit_status(kw, "pending", "排队中...")

    partial_inputs = set()
    for kw in keywords:
        if task.mode in DOUYIN_WRITE_MODES:
            emit_status(kw, "running", "正在执行已确认的单次账号操作...")
        else:
            emit_status(kw, "running", f"正在抓取（目标: {max_items} 项）...")

        safe_kw = _safe_name(kw)
        output_dir = os.path.join(OUTPUT_DIR, platform, safe_kw)  # xhs 用;tiktok/ins adapter 自算
        ctx = CrawlerContext(
            keyword=kw, output_dir=output_dir, sink=None,
            emit_log=emit_log, max_items=max_items, task_id=task_id, dp=dp,
            mode=task.mode, login_type=task.login_type,
            include_comments=task.include_comments,
            include_sub_comments=task.include_sub_comments,
            options=effective_options,
        )
        try:
            count = crawler.run(ctx) or 0
            task.counts[kw] = count
            _set_task(task)
            if platform == "douyin" and task.mode == "live":
                try:
                    live_stats = CONTENT_REPOSITORY.stats(platform=platform, task_id=task_id)
                    live_content = CONTENT_REPOSITORY.list(
                        "content", platform=platform, task_id=task_id,
                        page=1, page_size=max(live_stats.get("content", 0), 1),
                    )["data"]
                    room_count = sum(1 for row in live_content if row.get("content_type") == "live")
                    product_count = sum(
                        1 for row in live_content if row.get("content_type") == "live_product"
                    )
                    message = (
                        f"直播采集成功：房间 {room_count} / 商品 {product_count} / "
                        f"事件 {live_stats.get('comment', 0)}"
                    )
                except Exception:
                    message = "直播采集完成，可点击“查看结果”确认明细"
            else:
                message = "账号操作完成" if task.mode in DOUYIN_WRITE_MODES else "采集完成"
            emit_status(kw, "success", message, count)
        except Exception as e:
            if platform == 'tiktok':
                from social_media.tiktok.read_collector import TikTokPartialError
                if isinstance(e, TikTokPartialError):
                    partial_inputs.add(kw)
                    task.counts[kw] = e.saved_count
                    _set_task(task)
                    emit_log('WARNING', f'[{kw}] 部分完成: {e}')
                    emit_status(kw, 'error', '部分完成，已保存数据可查看', e.saved_count)
                    continue
            emit_log("ERROR", f"[{kw}] 发生致命异常: {e}")
            task.counts[kw] = 0
            _set_task(task)
            message = (
                "账号操作失败（为避免重复操作，不会自动重试）"
                if task.mode in DOUYIN_WRITE_MODES else "已中断（可提取现有文件）"
            )
            emit_status(kw, "error", message, 0)

    failures = sum(1 for count in task.counts.values() if count == 0)
    successes = len(task.counts) - failures
    if partial_inputs:
        task.status = "partial"
        task.message = f"部分完成：{len(partial_inputs)} 项采集中断，已保存数据保留；{failures} 项无结果或失败"
    elif failures and successes:
        task.status = "partial"
        task.message = f"部分完成：{successes} 项成功，{failures} 项无结果或失败"
    elif failures:
        task.status = "failed"
        task.message = "所有输入均无结果或执行失败"
    else:
        task.status = "completed"
        task.message = "全部完成"
    task.end_ts = time.time()
    _set_task(task)
    _drop_ephemeral_options(task_id)
    emit_status("ALL", "finished", "全部任务结束")
    del TASK_EVENT_CONTEXT.task_id


# ================= 5. JSONL 索引读取(展示页数据源) =================
def _load_index(platform: str) -> list:
    records = []
    paths = []
    if platform:
        p = os.path.join(OUTPUT_DIR, platform, "_index.jsonl")
        if os.path.exists(p):
            paths.append(p)
    else:
        if os.path.isdir(OUTPUT_DIR):
            for name in os.listdir(OUTPUT_DIR):
                p = os.path.join(OUTPUT_DIR, name, "_index.jsonl")
                if os.path.exists(p):
                    paths.append(p)
    for p in paths:
        try:
            with open(p, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        records.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except Exception as e:
            logger.warning(f"读取索引失败 {p}: {e}")
    return records


def _filter_records(records: list, task_id: str, keyword: str) -> list:
    if task_id:
        records = [r for r in records if r.get("task_id") == task_id]
    if keyword:
        records = [r for r in records if keyword.lower() in (r.get("keyword") or "").lower()]
    records.sort(key=lambda r: r.get("ts", 0), reverse=True)
    return records


def _task_files(task_id: str) -> list:
    """从索引取某任务的全部 localPath(供 ZIP 打包,统一各平台目录差异)。"""
    files = []
    if os.path.isdir(OUTPUT_DIR):
        for name in os.listdir(OUTPUT_DIR):
            p = os.path.join(OUTPUT_DIR, name, "_index.jsonl")
            if not os.path.exists(p):
                continue
            try:
                with open(p, "r", encoding="utf-8") as f:
                    for line in f:
                        line = line.strip()
                        if not line:
                            continue
                        try:
                            r = json.loads(line)
                        except json.JSONDecodeError:
                            continue
                        if r.get("task_id") == task_id:
                            lp = r.get("localPath")
                            if lp and os.path.isfile(lp) and lp not in files:
                                files.append(lp)
            except Exception:
                continue
    return files


# ================= 6. 临时 ZIP 清理 =================
def remove_tmp_zip(filepath: str):
    if os.path.exists(filepath):
        os.remove(filepath)
        logger.info(f"♻️ 临时压缩包已自动清理: {filepath}")


# ================= 7. 路由:前端页面 =================
@app.get("/", response_class=HTMLResponse)
async def page_nav(request: Request):
    return templates.TemplateResponse("index_nav.html", {"request": request})


@app.get("/console", response_class=HTMLResponse)
async def page_console(request: Request):
    return templates.TemplateResponse("index.html", {
        "request": request,
        "page_platform": "",
        "page_title": "统一采集中心",
        "page_subtitle": "一个工作台管理全部平台任务、实时日志与数据资产",
        "page_eyebrow": "SOCIAL MEDIA OPERATIONS",
        "page_icon": "◎",
        "page_features": ["13 个数据源", "统一任务队列", "实时日志", "结构化导出"],
        "nav_active": "console",
    })


@app.get("/xhs", response_class=HTMLResponse)
async def page_xhs(request: Request):
    return templates.TemplateResponse("index.html", {
        "request": request,
        "page_platform": "xhs",
        "page_title": "小红书内容工作台",
        "page_subtitle": "搜索发现、笔记详情、评论研究与创作者主页采集",
        "page_eyebrow": "XIAOHONGSHU CONTENT LAB",
        "page_icon": "小",
        "page_features": ["笔记搜索", "详情与媒体", "评论研究", "创作者主页"],
    })


OVERSEAS_WORKSPACES = {
    "ins": {
        "title": "Instagram 内容工作台", "subtitle": "博主主页图片与媒体批量采集，低于 1080p 自动丢弃",
        "eyebrow": "INSTAGRAM MEDIA LAB", "icon": "In",
        "features": ["主页媒体采集", "1080p 高清过滤", "打包下载"],
        "notice": "低于 1080p 的图片会被自动丢弃；打包下载需要时间，请耐心等待。",
    },
    "tiktok": {
        "title": "TikTok 内容工作台", "subtitle": "博主主页视频、作者指标与公开评论采集",
        "eyebrow": "TIKTOK MEDIA LAB", "icon": "Tk",
        "features": ["API 采集", "作者与作品数据", "视频直链", "评论分页"],
        "notice": "默认使用逆向 API + 本地 Cookie，无需浏览器。详情模式保存视频资料和直链，可勾选一级评论；主页模式读取作者作品。API 不自动下载视频。二级回复需完整 API 会话；原浏览器模式仅作兼容保留。",
    },
    "youtube": {
        "title": "YouTube 内容工作台", "subtitle": "频道视频抓取 · yt-dlp 音画分离 + FFmpeg 合成",
        "eyebrow": "YOUTUBE CHANNEL LAB", "icon": "Yt",
        "features": ["频道视频采集", "音画合成", "打包下载"],
        "notice": "依赖本机代理 7890、ffmpeg 与 yt-dlp；频道链接建议以 /videos 结尾；首次使用请在弹出的浏览器完成登录/验证。",
    },
    "facebook": {
        "title": "Facebook 内容工作台", "subtitle": "Reel / 视频页直链抓取与主页 Reels 列表滚动采集",
        "eyebrow": "FACEBOOK REELS LAB", "icon": "Fb",
        "features": ["Reel 直链", "主页滚动采集", "打包下载"],
        "notice": "多数视频需要登录，请先在弹出的浏览器里登录并保存登录态；直链失败时自动走 yt-dlp 兜底。",
    },
    "twitter": {
        "title": "X / Twitter 内容工作台", "subtitle": "公开内容采集 · 单条发帖 · 回复 · Thread 连续发布",
        "eyebrow": "X CONTENT INTELLIGENCE", "icon": "𝕏",
        "features": ["关键词搜索", "推文详情", "作者时间线", "评论与媒体 URL", "Thread 发布"],
        "notice": "采集只保存公开数据与原始媒体 URL，不下载视频。发布 / Thread 是独立标签，需预览账号并人工确认。登录 Cookie 放到 output/.browser_data/twitter/cookie.txt；代理可用 X_PROXY 或 TWITTER_PROXY 配置。",
    },
}


def _workspace_context(request: Request, platform: str, meta: dict) -> dict:
    return {
        "request": request,
        "page_platform": platform,
        "page_title": meta["title"],
        "page_subtitle": meta["subtitle"],
        "page_eyebrow": meta["eyebrow"],
        "page_icon": meta["icon"],
        "page_features": meta["features"],
        "page_notice": meta.get("notice", ""),
    }


@app.get("/ins", response_class=HTMLResponse)
async def page_ins(request: Request):
    return templates.TemplateResponse("index.html", _workspace_context(request, "ins", OVERSEAS_WORKSPACES["ins"]))


@app.get("/tiktok", response_class=HTMLResponse)
async def page_tiktok(request: Request):
    return templates.TemplateResponse("index.html", _workspace_context(request, "tiktok", OVERSEAS_WORKSPACES["tiktok"]))


@app.get("/youtube", response_class=HTMLResponse)
async def page_youtube(request: Request):
    return templates.TemplateResponse("index.html", _workspace_context(request, "youtube", OVERSEAS_WORKSPACES["youtube"]))


@app.get("/douyin", response_class=HTMLResponse)
async def page_douyin(request: Request):
    return templates.TemplateResponse("index.html", {
        "request": request,
        "page_platform": "douyin",
        "page_title": "抖音实时内容工作台",
        "page_subtitle": "视频、用户、直播、商品与互动操作集中管理",
        "page_eyebrow": "DOUYIN LIVE INTELLIGENCE",
        "page_icon": "抖",
        "page_features": ["视频与用户搜索", "直播事件", "评论研究", "账号操作保护"],
    })


DOMESTIC_WORKSPACES = {
    "bilibili": {
        "title": "哔哩哔哩内容工作台", "subtitle": "视频、UP 主、热门、直播与评论数据采集",
        "eyebrow": "BILIBILI CONTENT INTELLIGENCE", "icon": "哔",
        "features": ["视频搜索", "UP 主投稿", "热门内容", "评论与直播"],
    },
    "kuaishou": {
        "title": "快手内容工作台", "subtitle": "短视频搜索、创作者主页与评论数据采集",
        "eyebrow": "KUAISHOU CONTENT INTELLIGENCE", "icon": "快",
        "features": ["视频搜索", "创作者主页", "详情数据", "评论研究"],
    },
    "weibo": {
        "title": "微博舆情工作台", "subtitle": "帖子搜索、用户主页与评论数据研究",
        "eyebrow": "WEIBO SOCIAL LISTENING", "icon": "微",
        "features": ["帖子搜索", "用户主页", "帖子详情", "评论研究"],
    },
    "tieba": {
        "title": "百度贴吧内容工作台", "subtitle": "贴吧帖子发现、详情与讨论数据采集",
        "eyebrow": "TIEBA COMMUNITY RESEARCH", "icon": "吧",
        "features": ["帖子搜索", "详情数据", "讨论评论", "结构化导出"],
    },
    "zhihu": {
        "title": "知乎内容工作台", "subtitle": "问题、回答、用户与评论数据研究",
        "eyebrow": "ZHIHU KNOWLEDGE RESEARCH", "icon": "知",
        "features": ["问题搜索", "回答详情", "用户内容", "评论研究"],
    },
    "channels": {
        "title": "微信视频号内容工作台", "subtitle": "视频号助手作品列表、互动指标、评论采集与无水印媒体归档",
        "eyebrow": "WECHAT CHANNELS LAB", "icon": "视",
        "features": ["作品列表采集", "评论监听", "无水印下载", "独立登录态"],
        "notice": "首次使用请先通过顶部「🔑 补登 / Cookie」或任务弹窗中的独立浏览器微信扫码登录视频号助手（channels.weixin.qq.com），登录态将持久保存在 output/.browser_data/channels。",
    },
}


@app.get("/workspace/{platform}", response_class=HTMLResponse)
async def page_platform_workspace(request: Request, platform: str):
    meta = DOMESTIC_WORKSPACES.get(platform)
    if meta is None:
        raise HTTPException(status_code=404, detail="未知的国内平台工作台")
    return templates.TemplateResponse("index.html", _workspace_context(request, platform, meta))


@app.get("/facebook", response_class=HTMLResponse)
async def page_facebook(request: Request):
    return templates.TemplateResponse("index.html", _workspace_context(request, "facebook", OVERSEAS_WORKSPACES["facebook"]))


@app.get("/twitter", response_class=HTMLResponse)
async def page_twitter(request: Request):
    return templates.TemplateResponse("index.html", _workspace_context(request, "twitter", OVERSEAS_WORKSPACES["twitter"]))


@app.get("/twitter/trends", response_class=HTMLResponse)
async def page_twitter_trends(request: Request):
    return templates.TemplateResponse(request=request, name="twitter_trends.html",
                                      context={"page_platform": "twitter", "nav_active": "twitter_trends"})


@app.get("/data", response_class=HTMLResponse)
async def page_data(request: Request):
    return templates.TemplateResponse("index_data.html", {"request": request, "nav_active": "data"})


# ================= 8. 路由:API =================
@app.get("/api/sources")
async def api_sources():
    return {"sources": list_sources()}


@app.post("/api/start_task")
async def start_task(req: ScrapeRequest):
    if req.platform not in SOURCE_FACTORY:
        return JSONResponse({"code": 400, "msg": f"未知平台: {req.platform}"}, status_code=400)
    crawler_cls = SOURCE_FACTORY[req.platform]
    capabilities = crawler_cls.capabilities
    mode = req.mode or capabilities.default_mode
    login_type = req.login_type or capabilities.default_login_method
    if mode not in capabilities.modes:
        return JSONResponse(
            {"code": 400, "msg": f"{crawler_cls.display_name or req.platform} 不支持 {mode} 模式"},
            status_code=400,
        )
    if login_type not in capabilities.login_methods:
        return JSONResponse({"code": 400, "msg": f"不支持的登录方式: {login_type}"}, status_code=400)
    if req.include_comments and not capabilities.supports_comments:
        return JSONResponse({"code": 400, "msg": "当前平台尚未接入评论采集"}, status_code=400)
    if req.include_sub_comments and not capabilities.supports_sub_comments:
        return JSONResponse({"code": 400, "msg": "当前平台尚未接入二级评论采集"}, status_code=400)
    if req.include_sub_comments and not req.include_comments:
        return JSONResponse({"code": 400, "msg": "采集二级评论前必须启用一级评论"}, status_code=400)
    if req.platform == "douyin" and req.include_comments and mode != "detail":
        return JSONResponse(
            {"code": 400, "msg": "抖音评论采集只允许在“单条详情”模式启用"}, status_code=400,
        )
    if req.platform == "douyin" and mode == "detail" and not req.include_comments:
        return JSONResponse(
            {"code": 400, "msg": "“视频评论采集”模式必须启用一级评论"}, status_code=400,
        )
    tiktok_api = req.platform == "tiktok" and login_type in {"api_cookie", "api_session"}
    if req.platform == "tiktok" and req.include_sub_comments and login_type != "api_session":
        return JSONResponse(
            {"code": 400, "msg": "TikTok 二级回复仅支持 api_session 模式"}, status_code=400,
        )
    if req.platform == "tiktok" and req.include_comments and mode != "detail" and not tiktok_api:
        return JSONResponse(
            {"code": 400, "msg": "TikTok 评论采集只允许在“单条详情”模式启用"}, status_code=400,
        )
    if req.platform == "tiktok" and mode == "detail" and not req.include_comments and not tiktok_api:
        return JSONResponse(
            {"code": 400, "msg": "TikTok 单条详情模式必须启用一级评论"}, status_code=400,
        )
    if _contains_sensitive_option(req.options):
        return JSONResponse(
            {"code": 400, "msg": "options 不允许包含 Cookie、Token、密码或 API Key；请使用私有环境配置"},
            status_code=400,
        )

    raw_inputs = req.inputs if req.inputs is not None else (req.keywords or [])
    valid_kws = [str(k).strip() for k in raw_inputs if str(k).strip()]
    if not valid_kws:
        return JSONResponse({"code": 400, "msg": "请输入至少一个有效项"}, status_code=400)

    if req.platform == "douyin" and mode == "detail" and req.include_comments:
        try:
            from social_media.douyin.comments import extract_aweme_id
            for value in valid_kws:
                extract_aweme_id(value)
        except ValueError as exc:
            return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    if req.platform == "tiktok" and mode == "detail":
        try:
            from social_media.tiktok.web_data import extract_video_id
            for value in valid_kws:
                extract_video_id(value)
        except ValueError as exc:
            return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)

    task_options = dict(req.options)
    if tiktok_api:
        try:
            from social_media.tiktok.read_collector import read_options
            from social_media.tiktok.readonly_api import tiktok_url
            valid_kws = [tiktok_url(value, video=mode == 'detail') for value in valid_kws]
            task_options = read_options(task_options)
        except ValueError as exc:
            return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    if req.platform == "weibo":
        try:
            task_options = _validate_weibo_options(task_options)
        except ValueError as exc:
            return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
    ephemeral_options: dict = {}
    if req.platform == "xhs":
        from common.input_normalizer import public_xhs_url
        private_urls = {}
        for index, value in enumerate(valid_kws):
            public_url = public_xhs_url(value)
            if public_url != value:
                private_urls[public_url] = value
                valid_kws[index] = public_url
        if private_urls:
            ephemeral_options["_xhs_private_urls"] = private_urls
    if req.platform == "douyin" and mode in DOUYIN_WRITE_MODES:
        if len(valid_kws) != 1:
            return JSONResponse(
                {"code": 400, "msg": "抖音账号写操作每次只能提交一个目标"}, status_code=400,
            )
        if req.include_comments or req.include_sub_comments:
            return JSONResponse(
                {"code": 400, "msg": "账号写操作不能同时启用评论采集"}, status_code=400,
            )
        if login_type != "browser_profile":
            return JSONResponse(
                {"code": 400, "msg": "抖音账号写操作必须选择浏览器登录态"}, status_code=400,
            )
        action_text = str(task_options.pop("action_text", "") or "")
        try:
            from social_media.douyin.actions import validate_action_request
            validate_action_request(
                mode, valid_kws[0], action_text,
                confirmed=task_options.get("confirm_write") is True,
            )
        except ValueError as exc:
            return JSONResponse({"code": 400, "msg": str(exc)}, status_code=400)
        # 评论和私信正文只驻留在任务进程内；SQLite 仅保存长度，不保存明文。
        ephemeral_options["action_text"] = action_text
        task_options["action_text_length"] = len(action_text)

    task_id = uuid.uuid4().hex[:12]
    task = TaskInfo(
        task_id=task_id, platform=req.platform, keywords=valid_kws,
        mode=mode, login_type=login_type, max_items=req.max_items,
        include_comments=req.include_comments,
        include_sub_comments=req.include_sub_comments,
        options=task_options,
    )
    _set_task(task)

    if ephemeral_options:
        with EPHEMERAL_OPTIONS_LOCK:
            EPHEMERAL_TASK_OPTIONS[task_id] = ephemeral_options

    try:
        PLATFORM_EXECUTOR.submit(req.platform, batch_runner, task_id)
    except Exception:
        _drop_ephemeral_options(task_id)
        raise
    return {"code": 200, "msg": "任务已加入队列", "task_id": task_id}


@app.get("/api/tasks")
async def api_tasks():
    with TASKS_LOCK:
        items = [t.to_dict() for t in TASKS.values()]
    items.sort(key=lambda t: t.get("start_ts", 0), reverse=True)
    return {"tasks": items}


@app.get("/api/task/{task_id}")
async def api_task_detail(task_id: str):
    t = _get_task(task_id) or TASK_REPOSITORY.get(task_id)
    if t is None:
        return JSONResponse({"code": 404, "msg": "任务不存在"}, status_code=404)
    return t.to_dict()


def _preview_record(dataset: str, record: dict) -> dict:
    """Return the useful, non-raw fields needed by the task result drawer."""
    if dataset == "content":
        return {
            key: record.get(key) for key in (
                "remote_id", "content_type", "source_url", "title", "description",
                "creator_name", "cover_url", "published_ts", "metrics", "updated_ts",
            )
        }
    if dataset == "comment":
        raw = record.get("raw") if isinstance(record.get("raw"), dict) else {}
        return {
            "remote_id": record.get("remote_id"),
            "content_remote_id": record.get("content_remote_id"),
            "creator_name": record.get("creator_name"),
            "text": record.get("text"),
            "like_count": record.get("like_count"),
            "published_ts": record.get("published_ts"),
            "updated_ts": record.get("updated_ts"),
            "event_type": raw.get("type", ""),
            "event_method": raw.get("method", ""),
        }
    if dataset == "creator":
        return {
            key: record.get(key) for key in (
                "remote_id", "name", "profile_url", "avatar_url", "bio", "metrics", "updated_ts",
            )
        }
    return {
        key: record.get(key) for key in (
            "remote_id", "content_remote_id", "media_type", "remote_url", "local_path",
            "width", "height", "duration", "updated_ts",
        )
    }


@app.get("/api/task/{task_id}/results")
async def api_task_results(task_id: str):
    task = _get_task(task_id) or TASK_REPOSITORY.get(task_id)
    if task is None:
        return JSONResponse({"code": 404, "msg": "任务不存在"}, status_code=404)

    stats = CONTENT_REPOSITORY.stats(platform=task.platform, task_id=task_id)
    datasets: dict[str, list[dict]] = {}
    raw_comments: list[dict] = []
    raw_content: list[dict] = []
    for dataset in ("content", "creator", "comment", "media"):
        total = stats.get(dataset, 0)
        # 页面最多展示 50 条；直播类型统计最多读取任务允许的 1000 条事件。
        page_size = min(max(total, 1), 1000 if dataset == "comment" else 50)
        rows = CONTENT_REPOSITORY.list(
            dataset, platform=task.platform, task_id=task_id, page=1, page_size=page_size,
        )["data"]
        if dataset == "comment":
            raw_comments = rows
        elif dataset == "content":
            raw_content = rows
        datasets[dataset] = [_preview_record(dataset, row) for row in rows[:50]]

    event_types: dict[str, int] = {}
    for record in raw_comments:
        raw = record.get("raw") if isinstance(record.get("raw"), dict) else {}
        event_type = str(raw.get("type") or "comment")
        event_types[event_type] = event_types.get(event_type, 0) + 1
    room_count = sum(1 for row in raw_content if row.get("content_type") == "live")
    product_count = sum(1 for row in raw_content if row.get("content_type") == "live_product")
    captured_count = sum(int(value or 0) for value in task.counts.values())
    record_count = sum(stats.values())

    return {
        "code": 200,
        "task": task.to_dict(),
        "summary": {
            "captured_count": captured_count,
            "record_count": record_count,
            "has_results": captured_count > 0 or record_count > 0,
            "stats": stats,
            "live": {
                "rooms": room_count,
                "products": product_count,
                "events": stats.get("comment", 0) if task.mode == "live" else 0,
                "event_types": event_types if task.mode == "live" else {},
            },
        },
        "datasets": datasets,
    }


@app.delete("/api/task/{task_id}")
async def api_delete_task(task_id: str):
    task = _get_task(task_id) or TASK_REPOSITORY.get(task_id)
    if task is None:
        return JSONResponse({"code": 404, "msg": "任务不存在"}, status_code=404)
    if task.status in {"pending", "running"}:
        return JSONResponse({"code": 409, "msg": "运行中的任务不能删除"}, status_code=409)
    with TASKS_LOCK:
        TASKS.pop(task_id, None)
    _drop_ephemeral_options(task_id)
    TASK_REPOSITORY.delete(task_id)
    return {"code": 200, "msg": "任务记录已删除；媒体文件仍保留"}


@app.get("/api/stream_events")
async def stream_events():
    async def event_generator():
        while True:
            if not event_queue.empty():
                yield f"data: {json.dumps(event_queue.get(), ensure_ascii=False)}\n\n"
            else:
                await asyncio.sleep(0.05)
    return StreamingResponse(event_generator(), media_type="text/event-stream")


@app.get("/api/data")
async def api_data(
    platform: str = "", task_id: str = "", keyword: str = "",
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=1000),
):
    records = _filter_records(_load_index(platform), task_id, keyword)
    total = len(records)
    start = (page - 1) * page_size
    page_records = records[start:start + page_size]
    total_pages = (total + page_size - 1) // page_size or 1
    return {"data": page_records, "total": total, "page": page,
            "page_size": page_size, "total_pages": total_pages}


@app.get("/api/export")
async def api_export(platform: str = "", task_id: str = "", keyword: str = "", format: str = "csv"):
    records = _filter_records(_load_index(platform), task_id, keyword)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    base_name = platform or "all"
    if format == "json":
        return {"success": True, "data": {
            "platform": base_name, "task_id": task_id or "",
            "total": len(records), "export_time": stamp, "records": records,
        }}
    buf = io.StringIO()
    fieldnames = ["source", "sourceId", "sourceUrl", "title", "width", "height",
                  "task_id", "keyword", "ts", "localPath", "previewUrl"]
    writer = csv.DictWriter(buf, fieldnames=fieldnames, extrasaction="ignore")
    writer.writeheader()
    for r in records:
        writer.writerow(r)
    fname = f"{base_name}_{stamp}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/api/entities")
async def api_entities(
    dataset: str = "content", platform: str = "", task_id: str = "", keyword: str = "",
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=1000),
):
    """查询规范化内容、作者、评论或媒体数据。"""
    if dataset not in DATASETS:
        return JSONResponse({"code": 400, "msg": f"未知数据集: {dataset}"}, status_code=400)
    return CONTENT_REPOSITORY.list(
        dataset, platform=platform, task_id=task_id, keyword=keyword,
        page=page, page_size=page_size,
    )


@app.get("/api/entities/stats")
async def api_entity_stats(platform: str = "", task_id: str = ""):
    return {"stats": CONTENT_REPOSITORY.stats(platform=platform, task_id=task_id)}


@app.get("/api/entities/export")
async def api_entities_export(
    dataset: str = "content", platform: str = "", task_id: str = "",
    keyword: str = "", format: str = "csv",
):
    if dataset not in DATASETS:
        return JSONResponse({"code": 400, "msg": f"未知数据集: {dataset}"}, status_code=400)
    result = CONTENT_REPOSITORY.list(
        dataset, platform=platform, task_id=task_id, keyword=keyword,
        page=1, page_size=100000,
    )
    records = result["data"]
    stamp = time.strftime("%Y%m%d_%H%M%S")
    if format == "json":
        return {"success": True, "data": {
            "dataset": dataset, "platform": platform or "all", "task_id": task_id,
            "total": len(records), "export_time": stamp, "records": records,
        }}
    fields = []
    for record in records:
        for key in record:
            if key not in fields:
                fields.append(key)
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction="ignore")
    writer.writeheader()
    for record in records:
        writer.writerow({
            key: json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else value
            for key, value in record.items()
        })
    fname = f"{platform or 'all'}_{dataset}_{stamp}.csv"
    return StreamingResponse(
        iter([buf.getvalue()]), media_type="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{fname}"'},
    )


@app.get("/api/download/{task_id}")
async def download_task(task_id: str, background_tasks: BackgroundTasks):
    """从索引取该任务全部文件,打包 ZIP,下载后自动清理。"""
    task = _get_task(task_id) or TASK_REPOSITORY.get(task_id)
    if task is None:
        return {"code": 404, "msg": "任务不存在"}

    files = _task_files(task_id)
    if not files:
        return {"code": 404, "msg": "该任务无可下载文件"}

    platform_dir = os.path.join(OUTPUT_DIR, task.platform)
    os.makedirs(platform_dir, exist_ok=True)
    zip_name = f"{task.platform}_{task_id}"
    zip_path = os.path.join(platform_dir, f"{zip_name}.zip")

    logger.info(f"📦 正在打包任务 {task_id} 的 {len(files)} 个文件 ...")
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for fpath in files:
            # 用所在目录名+文件名作为 zip 内路径,保留分类
            parent = os.path.basename(os.path.dirname(fpath))
            zf.write(fpath, arcname=os.path.join(parent, os.path.basename(fpath)))

    background_tasks.add_task(remove_tmp_zip, zip_path)
    return FileResponse(path=zip_path, filename=f"{zip_name}_图包.zip", media_type="application/zip")


# ================= 启动 =================
if __name__ == "__main__":
    import socket
    import uvicorn

    def _is_lan_ip(ip: str) -> bool:
        parts = ip.split(".")
        if len(parts) != 4:
            return False
        try:
            a, b = int(parts[0]), int(parts[1])
        except ValueError:
            return False
        if ip.startswith("127.") or ip.startswith("198.18.") or ip.startswith("198.19."):
            return False
        return (
            a == 10
            or (a == 172 and 16 <= b <= 31)
            or (a == 192 and b == 168)
        )

    def get_host_ip():
        # 优先选真实局域网网卡，避开 Clash/TUN 一类 198.18.x 虚拟地址
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                if _is_lan_ip(ip):
                    return ip
        except OSError:
            pass

        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(("192.168.110.1", 80))
            ip = s.getsockname()[0]
            if _is_lan_ip(ip):
                return ip
        except OSError:
            pass
        finally:
            s.close()
        return "127.0.0.1"

    local_ip = get_host_ip()
    port = 9000

    print("=" * 60)
    print(f"👉 局域网访问: http://{local_ip}:{port}")
    print("=" * 60 + "\n")
    
    # host="0.0.0.0" 必须保留，允许局域网外部设备连入
    uvicorn.run(app, host="0.0.0.0", port=port)
