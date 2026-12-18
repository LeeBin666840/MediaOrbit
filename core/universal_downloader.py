"""
core.universal_downloader
LibreGet 风格首页通用视频/音频/HLS(m3u8)直连解析与下载引擎。

基于项目已安装的 yt-dlp 与内置 ffmpeg-master-latest-win64-gpl，支持 1,800+ 网站单条媒体嗅探、
多清晰度选择（最高画质/1080p/720p/仅音频）、自动挂载本机代理与已配置平台 Cookie，
下载完成后自动写入 output/universal/ 并登记到统一内容仓库与 _index.jsonl，完全独立于各平台爬虫代码。
"""

from __future__ import annotations

import os
import re
import shutil
import socket
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse
from loguru import logger
from pydantic import BaseModel, Field

from common.paths import BROWSER_DATA_ROOT, OUTPUT_ROOT, PROJECT_ROOT
from core.content_repository import ContentRepository
from core.indexing import index_files
from setting import ConfigKey, Setting


UNIVERSAL_OUTPUT_ROOT = OUTPUT_ROOT / "universal"
UNIVERSAL_OUTPUT_ROOT.mkdir(parents=True, exist_ok=True)


def _ffmpeg_location() -> str | None:
    configured = os.getenv("FFMPEG_LOCATION", "").strip()
    if configured and Path(configured).exists():
        return configured
    executable = shutil.which("ffmpeg")
    if executable:
        return str(Path(executable).parent)
    candidates = (
        PROJECT_ROOT / "ffmpeg-master-latest-win64-gpl" / "bin" / "ffmpeg.exe",
        PROJECT_ROOT
        / "ffmpeg-master-latest-win64-gpl"
        / "ffmpeg-master-latest-win64-gpl"
        / "bin"
        / "ffmpeg.exe",
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate.parent)
    return None


def _validate_public_http_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        raise ValueError("请输入有效的视频或媒体链接")
    parsed = urlparse(url)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        raise ValueError("仅支持 http:// 或 https:// 开头的链接")
    host = (parsed.hostname or "").lower()
    if host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.startswith("127."):
        raise ValueError("安全限制：不允许请求本机回环地址")
    return url


DOMESTIC_NO_PROXY_DOMAINS = (
    "bilibili.com", "b23.tv", "hdslb.com", "douyin.com", "iesdouyin.com",
    "xiaohongshu.com", "xhslink.com", "xhscdn.com", "kuaishou.com", "yximgs.com",
    "weibo.com", "weibo.cn", "weibocdn.com", "zhihu.com", "baidu.com",
    "qq.com", "youku.com", "iqiyi.com", "acfun.cn", "163.com", "sohu.com",
)


def _is_domestic_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return any(host == d or host.endswith("." + d) for d in DOMESTIC_NO_PROXY_DOMAINS)


def _detect_proxy(use_proxy: bool = True, url: str = "") -> str | None:
    if not use_proxy:
        return None
    if url and _is_domestic_url(url):
        return None
    custom = os.getenv("YTDLP_PROXY", "").strip() or os.getenv("HTTP_PROXY_URL", "").strip()
    if custom:
        try:
            parsed = urlparse(custom)
            if parsed.hostname and parsed.port:
                with socket.create_connection((parsed.hostname, parsed.port), timeout=0.8):
                    return custom
        except OSError:
            pass
    try:
        proxies = Setting.get(ConfigKey.PROXIES) or {}
        candidate = proxies.get("http") or proxies.get("https")
        if candidate:
            parsed = urlparse(candidate)
            if parsed.hostname and parsed.port:
                with socket.create_connection((parsed.hostname, parsed.port), timeout=0.8):
                    return candidate
    except Exception:
        pass
    # 探测默认 7890
    try:
        with socket.create_connection(("127.0.0.1", 7890), timeout=0.6):
            return "http://127.0.0.1:7890"
    except OSError:
        return None


def _inject_cookies_into_ydl(ydl: Any, url: str, cookie_header: str) -> None:
    """将键值对 Cookie 注入 yt-dlp cookiejar，避免 Passing cookies as a header 弃用告警。"""
    if not cookie_header:
        return
    import http.cookiejar

    host = (urlparse(url).hostname or "").lower()
    if not host:
        return
    parts = host.split(".")
    domain = "." + ".".join(parts[-2:]) if len(parts) >= 2 else host
    for pair in cookie_header.split(";"):
        if "=" not in pair:
            continue
        k, v = pair.split("=", 1)
        k, v = k.strip(), v.strip()
        if not k:
            continue
        c = http.cookiejar.Cookie(
            version=0, name=k, value=v, port=None, port_specified=False,
            domain=domain, domain_specified=True, domain_initial_dot=domain.startswith("."),
            path="/", path_specified=True, secure=True, expires=None, discard=True,
            comment=None, comment_url=None, rest={}, rfc2109=False,
        )
        ydl.cookiejar.set_cookie(c)


def _friendly_ytdlp_error(raw_err: str, url: str, proxy: str | None) -> str:
    host = (urlparse(url).hostname or "目标站点").lower()
    if "OPENSSL_internal" in raw_err or "TLS connect error" in raw_err or "UNEXPECTED_EOF_WHILE_READING" in raw_err or "EOF occurred in violation of protocol" in raw_err:
        if proxy:
            return (
                f"代理 ({proxy}) 访问 {host} 时 TLS 握手被重置（常见原因：Clash 当前规则分流中 {host} 未走可用海外节点，"
                f"或当前节点不支持 {host}）。建议将 Clash 切换为「全局 (Global)」模式或更换支持该站点的节点后重试。"
            )
        return f"直连访问 {host} 时 TLS 握手被阻断，请开启本机代理 (127.0.0.1:7890) 后重试。"
    cleaned = re.sub(r"\x1b\[[0-9;]*m", "", raw_err)
    cleaned = re.sub(r";?\s*please report this issue on https://github\.com/yt-dlp/yt-dlp/issues.*", "", cleaned, flags=re.I)
    return cleaned.strip()[-280:]


def _match_platform_cookie_header(url: str) -> tuple[str, str]:
    """根据域名自动匹配本机 .env 或 output/.browser_data 中的 Cookie 字符串，返回 (平台名, Cookie串)。"""
    host = (urlparse(url).hostname or "").lower()
    mapping = [
        (("xiaohongshu.com", "xhslink.com"), "xhs", ("XHS_COOKIE",), BROWSER_DATA_ROOT / "xiaohongshu" / "cookie.txt"),
        (("douyin.com",), "douyin", ("DOUYIN_COOKIE",), BROWSER_DATA_ROOT / "douyin" / "cookie.txt"),
        (("bilibili.com", "b23.tv"), "bilibili", ("BILIBILI_COOKIE",), BROWSER_DATA_ROOT / "bilibili" / "cookie.txt"),
        (("tiktok.com",), "tiktok", ("TIKTOK_COOKIE",), BROWSER_DATA_ROOT / "tiktok" / "cookie.txt"),
        (("twitter.com", "x.com"), "twitter", ("X_COOKIES", "X_COOKIE"), BROWSER_DATA_ROOT / "twitter" / "cookie.txt"),
        (("weibo.com", "weibo.cn"), "weibo", ("WEIBO_COOKIE",), BROWSER_DATA_ROOT / "weibo" / "cookie.txt"),
        (("instagram.com",), "ins", ("INSTAGRAM_COOKIE",), BROWSER_DATA_ROOT / "instagram" / "cookie.txt"),
        (("kuaishou.com",), "kuaishou", ("KUAISHOU_COOKIE",), BROWSER_DATA_ROOT / "kuaishou" / "cookie.txt"),
    ]
    for domains, plat, env_keys, cookie_file in mapping:
        if any(d in host for d in domains):
            for env_key in env_keys:
                val = os.getenv(env_key, "").strip()
                if val and "=" in val:
                    return plat, val
            if cookie_file.is_file():
                try:
                    text = cookie_file.read_text(encoding="utf-8", errors="ignore").strip()
                    if text and "=" in text and not text.startswith("# Netscape"):
                        return plat, text.splitlines()[0].strip()
                except OSError:
                    pass
            return plat, ""
    return "universal", ""


def _safe_folder_name(text: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|\s]+', "_", (text or "").strip())
    return cleaned[:40].strip("_") or "media"


def _format_selector(quality: str, has_ffmpeg: bool) -> tuple[str, bool]:
    """返回 (yt-dlp format 表达式, 是否仅音频)。"""
    q = (quality or "best").lower().strip()
    if q == "audio":
        return "bestaudio[ext=m4a]/bestaudio/best", True
    if not has_ffmpeg:
        if q == "720p":
            return "best[height<=720][ext=mp4]/best[height<=720]/best", False
        if q == "1080p":
            return "best[height<=1080][ext=mp4]/best[height<=1080]/best", False
        return "best[ext=mp4]/best", False
    if q == "720p":
        return "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/best[height<=720][ext=mp4]/best[height<=720]/best", False
    if q == "1080p":
        return "bestvideo[height<=1080][ext=mp4]+bestaudio[ext=m4a]/best[height<=1080][ext=mp4]/best[height<=1080]/best", False
    return "bestvideo[ext=mp4]+bestaudio[ext=m4a]/bestvideo+bestaudio/best[ext=mp4]/best", False


def _summarize_qualities(info: dict[str, Any], has_ffmpeg: bool) -> list[dict[str, Any]]:
    formats = info.get("formats") or []
    heights = sorted(
        {
            int(f.get("height"))
            for f in formats
            if isinstance(f, dict) and isinstance(f.get("height"), (int, float)) and int(f.get("height")) > 0
        },
        reverse=True,
    )
    max_h = heights[0] if heights else 0
    best_label = f"🎬 最高画质 ({max_h}p MP4)" if max_h else "🎬 最高画质 (MP4 原画)"
    options = [
        {"id": "best", "label": best_label, "badge": f"{max_h}p" if max_h else "BEST"},
        {"id": "1080p", "label": "📺 1080p 高清 (MP4)", "badge": "1080P"},
        {"id": "720p", "label": "📺 720p 标准 (MP4)", "badge": "720P"},
        {"id": "audio", "label": "🎵 仅提取音频 (M4A/MP3)", "badge": "AUDIO"},
    ]
    if not has_ffmpeg:
        options[0]["label"] += " · 单流"
    return options


def probe_media_url(raw_url: str, use_proxy: bool = True) -> dict[str, Any]:
    """使用 yt-dlp 嗅探单条链接元数据与可用清晰度档位。"""
    url = _validate_public_http_url(raw_url)
    import yt_dlp

    proxy = _detect_proxy(use_proxy, url=url)
    plat, cookie_header = _match_platform_cookie_header(url)
    ffmpeg_dir = _ffmpeg_location()

    ydl_opts: dict[str, Any] = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "skip_download": True,
        "nocheckcertificate": True,
        "socket_timeout": 15,
        "js_runtimes": {"node": {}},
    }
    if proxy:
        ydl_opts["proxy"] = proxy
    if ffmpeg_dir:
        ydl_opts["ffmpeg_location"] = ffmpeg_dir

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        _inject_cookies_into_ydl(ydl, url, cookie_header)
        info = ydl.extract_info(url, download=False)
        if info and "entries" in info and isinstance(info["entries"], list) and info["entries"]:
            info = info["entries"][0]
        if not isinstance(info, dict):
            raise RuntimeError("未能解析出有效的媒体信息")

    duration = int(info.get("duration") or 0)
    extractor = str(info.get("extractor_key") or info.get("extractor") or plat or "Universal")
    qualities = _summarize_qualities(info, has_ffmpeg=bool(ffmpeg_dir))
    return {
        "url": url,
        "title": str(info.get("title") or "未命名媒体"),
        "uploader": str(info.get("uploader") or info.get("channel") or info.get("creator") or ""),
        "duration": duration,
        "thumbnail": str(info.get("thumbnail") or ""),
        "extractor": extractor,
        "platform": plat,
        "webpage_url": str(info.get("webpage_url") or url),
        "remote_id": str(info.get("id") or uuid.uuid4().hex[:10]),
        "has_ffmpeg": bool(ffmpeg_dir),
        "proxy_used": proxy or "",
        "cookie_attached": bool(cookie_header),
        "qualities": qualities,
    }


@dataclass
class UniversalDownloadJob:
    job_id: str
    url: str
    quality: str = "best"
    status: str = "pending"  # pending | downloading | merging | completed | failed
    percent: float = 0.0
    speed_text: str = ""
    eta_text: str = ""
    message: str = "准备启动 yt-dlp..."
    title: str = ""
    extractor: str = ""
    platform: str = "universal"
    thumbnail: str = ""
    file_path: str = ""
    file_name: str = ""
    preview_url: str = ""
    created_ts: float = field(default_factory=time.time)
    finished_ts: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "job_id": self.job_id,
            "url": self.url,
            "quality": self.quality,
            "status": self.status,
            "percent": round(self.percent, 1),
            "speed_text": self.speed_text,
            "eta_text": self.eta_text,
            "message": self.message,
            "title": self.title,
            "extractor": self.extractor,
            "platform": self.platform,
            "thumbnail": self.thumbnail,
            "file_name": self.file_name,
            "preview_url": self.preview_url,
            "download_url": f"/api/universal/file/{self.job_id}" if self.file_path else "",
            "created_ts": self.created_ts,
            "finished_ts": self.finished_ts,
        }


class UniversalDownloadService:
    def __init__(
        self,
        content_repo: ContentRepository | None = None,
        emit_log: Callable[[str, str], None] | None = None,
    ):
        self.content_repo = content_repo
        self.emit_log = emit_log or (lambda level, msg: logger.info(f"[{level}] {msg}"))
        self.jobs: dict[str, UniversalDownloadJob] = {}
        self.lock = threading.Lock()

    def get_job(self, job_id: str) -> UniversalDownloadJob | None:
        with self.lock:
            return self.jobs.get(job_id)

    def list_jobs(self, limit: int = 15) -> list[dict[str, Any]]:
        with self.lock:
            items = sorted(self.jobs.values(), key=lambda j: j.created_ts, reverse=True)[:limit]
        return [j.to_dict() for j in items]

    def start_download(self, raw_url: str, quality: str = "best", use_proxy: bool = True) -> UniversalDownloadJob:
        url = _validate_public_http_url(raw_url)
        plat, _ = _match_platform_cookie_header(url)
        job_id = "dl_" + uuid.uuid4().hex[:10]
        job = UniversalDownloadJob(
            job_id=job_id,
            url=url,
            quality=quality or "best",
            platform=plat,
        )
        with self.lock:
            self.jobs[job_id] = job

        thread = threading.Thread(
            target=self._run_download_worker,
            args=(job_id, use_proxy),
            daemon=True,
        )
        thread.start()
        return job

    def _run_download_worker(self, job_id: str, use_proxy: bool) -> None:
        job = self.get_job(job_id)
        if job is None:
            return
        import yt_dlp

        job.status = "downloading"
        job.message = "正在连接源站并解析媒体流..."
        proxy = _detect_proxy(use_proxy, url=job.url)
        plat, cookie_header = _match_platform_cookie_header(job.url)
        ffmpeg_dir = _ffmpeg_location()
        fmt_expr, is_audio = _format_selector(job.quality, has_ffmpeg=bool(ffmpeg_dir))

        host_folder = _safe_folder_name(urlparse(job.url).hostname or plat or "universal")
        target_dir = UNIVERSAL_OUTPUT_ROOT / host_folder
        target_dir.mkdir(parents=True, exist_ok=True)

        final_files: list[str] = []

        def _progress_hook(d: dict[str, Any]) -> None:
            st = d.get("status")
            if st == "downloading":
                job.status = "downloading"
                total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
                downloaded = d.get("downloaded_bytes") or 0
                if total > 0:
                    job.percent = min(99.0, (downloaded / total) * 100.0)
                spd = d.get("speed")
                if spd:
                    job.speed_text = f"{spd / (1024 * 1024):.2f} MB/s"
                eta = d.get("eta")
                if isinstance(eta, (int, float)) and eta >= 0:
                    job.eta_text = f"剩余 {int(eta)}s"
                job.message = f"正在拉取媒体流 ({job.percent:.1f}%)"
            elif st == "finished":
                fn = d.get("filename")
                if fn:
                    final_files.append(str(fn))
                job.status = "merging"
                job.percent = 99.5
                job.message = "分片下载完成，FFmpeg 正在封装合成..."

        ydl_opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "noplaylist": True,
            "windowsfilenames": True,
            "nocheckcertificate": True,
            "format": fmt_expr,
            "outtmpl": str(target_dir / f"{job_id}_%(id).32B_%(title).60B.%(ext)s"),
            "progress_hooks": [_progress_hook],
            "socket_timeout": 25,
            "retries": 5,
            "fragment_retries": 5,
            "js_runtimes": {"node": {}},
        }
        if not is_audio and ffmpeg_dir:
            ydl_opts["merge_output_format"] = "mp4"
        if proxy:
            ydl_opts["proxy"] = proxy
        if ffmpeg_dir:
            ydl_opts["ffmpeg_location"] = ffmpeg_dir

        try:
            self.emit_log("INFO", f"[LibreGet 直连] 开始下载: {job.url} (画质: {job.quality})")
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                _inject_cookies_into_ydl(ydl, job.url, cookie_header)
                info = ydl.extract_info(job.url, download=True)
                if info and "entries" in info and isinstance(info["entries"], list) and info["entries"]:
                    info = info["entries"][0]
                if isinstance(info, dict):
                    job.title = str(info.get("title") or job.title or "直连下载媒体")
                    job.thumbnail = str(info.get("thumbnail") or "")
                    job.extractor = str(info.get("extractor_key") or info.get("extractor") or plat)
                    prepared = ydl.prepare_filename(info)
                    if prepared:
                        final_files.insert(0, prepared)

            resolved_path = self._locate_output_file(target_dir, job_id, final_files)
            if not resolved_path:
                raise RuntimeError("yt-dlp 执行完毕，但未找到落盘媒体文件")

            job.file_path = str(resolved_path)
            job.file_name = resolved_path.name
            rel_preview = resolved_path.relative_to(OUTPUT_ROOT).as_posix()
            job.preview_url = f"/outputs/{rel_preview}"
            job.percent = 100.0
            job.status = "completed"
            job.finished_ts = time.time()
            job.message = f"下载完成：{job.file_name}"

            # 1) 登记到 _index.jsonl
            index_files(
                "universal",
                str(target_dir),
                f"universal/{host_folder}",
                job_id,
                job.url,
                self.emit_log,
                filenames={resolved_path.name},
            )
            # 2) 登记到 SQLite 统一内容仓库，方便在 /data 画廊直接展示
            if self.content_repo is not None:
                try:
                    eff_plat = plat if plat != "universal" else "youtube"
                    self.content_repo.upsert_content({
                        "platform": eff_plat,
                        "remote_id": job_id,
                        "task_id": job_id,
                        "keyword": job.url,
                        "content_type": "audio" if is_audio else "video",
                        "title": job.title or job.file_name,
                        "description": f"首页 yt-dlp 直连下载 ({job.quality}) · 来源: {job.extractor or host_folder}",
                        "source_url": job.url,
                        "cover_url": job.thumbnail or job.preview_url,
                        "creator_name": job.extractor or host_folder,
                        "published_ts": int(time.time()),
                        "metrics": {"quality": job.quality, "file": job.file_name},
                    })
                    self.content_repo.upsert_media({
                        "platform": eff_plat,
                        "remote_id": f"{job_id}_media",
                        "task_id": job_id,
                        "content_remote_id": job_id,
                        "media_type": "audio" if is_audio else "video",
                        "remote_url": job.url,
                        "local_path": job.file_path,
                    })
                except Exception as db_err:
                    logger.warning(f"写入统一内容仓库失败(不影响下载文件): {db_err}")

            self.emit_log("INFO", f"[LibreGet 直连] 下载成功: {job.file_path}")
        except Exception as exc:
            err_text = _friendly_ytdlp_error(str(exc), job.url, proxy)
            job.status = "failed"
            job.finished_ts = time.time()
            job.message = f"下载失败: {err_text}"
            self.emit_log("ERROR", f"[LibreGet 直连] {job.url} 失败: {err_text}")

    @staticmethod
    def _locate_output_file(target_dir: Path, job_id: str, candidates: list[str]) -> Path | None:
        def complete(path):
            return (path.parent.resolve() == target_dir.resolve()
                    and path.name.startswith(job_id + "_")
                    and path.is_file() and path.stat().st_size > 0
                    and not re.search(r"\.(?:part(?:-Frag\d+)?|ytdl|tmp|temp|json|jpg|png|webp)$"
                                      r"|\.(?:f\d+[\w-]*|temp|part)\.[^.]+$", path.name, re.I))

        for raw in candidates:
            candidate = Path(raw)
            for path in (candidate, candidate.with_suffix(".mp4")):
                if complete(path):
                    return path
        if target_dir.is_dir():
            return max((p for p in target_dir.iterdir() if complete(p)),
                       key=lambda p: p.stat().st_mtime_ns, default=None)
        return None


class UniversalProbeRequest(BaseModel):
    url: str = Field(..., description="任意支持站点的视频、音频或 m3u8 链接")
    use_proxy: bool = Field(default=True, description="是否自动使用本机代理")


class UniversalDownloadRequest(BaseModel):
    url: str = Field(..., description="任意支持站点的视频、音频或 m3u8 链接")
    quality: str = Field(default="best", description="画质档位: best / 1080p / 720p / audio")
    use_proxy: bool = Field(default=True, description="是否自动使用本机代理")


def create_universal_router(
    content_repo: ContentRepository | None = None,
    emit_log: Callable[[str, str], None] | None = None,
) -> tuple[APIRouter, UniversalDownloadService]:
    router = APIRouter(prefix="/api/universal", tags=["universal"])
    service = UniversalDownloadService(content_repo=content_repo, emit_log=emit_log)

    @router.post("/probe")
    async def api_universal_probe(req: UniversalProbeRequest):
        try:
            data = probe_media_url(req.url, use_proxy=req.use_proxy)
            return {"code": 200, "data": data}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except Exception as exc:
            # 即使部分站点反爬拒绝 --dump-json 预解析，也返回可直连尝试的兜底档案
            proxy = _detect_proxy(req.use_proxy, url=req.url)
            err_msg = _friendly_ytdlp_error(str(exc), req.url, proxy)
            return {
                "code": 206,
                "msg": err_msg,
                "data": {
                    "url": req.url.strip(),
                    "title": req.url.strip(),
                    "uploader": "",
                    "duration": 0,
                    "thumbnail": "",
                    "extractor": "Direct / Fallback",
                    "platform": "universal",
                    "webpage_url": req.url.strip(),
                    "remote_id": uuid.uuid4().hex[:8],
                    "has_ffmpeg": bool(_ffmpeg_location()),
                    "proxy_used": proxy or "",
                    "cookie_attached": False,
                    "qualities": [
                        {"id": "best", "label": "🎬 最高画质 (MP4 自动合成)", "badge": "BEST"},
                        {"id": "1080p", "label": "📺 1080p 高清 (MP4)", "badge": "1080P"},
                        {"id": "720p", "label": "📺 720p 标准 (MP4)", "badge": "720P"},
                        {"id": "audio", "label": "🎵 仅提取音频 (M4A/MP3)", "badge": "AUDIO"},
                    ],
                },
            }

    @router.post("/download")
    async def api_universal_download(req: UniversalDownloadRequest):
        if req.quality not in {"best", "1080p", "720p", "audio"}:
            raise HTTPException(status_code=400, detail="不支持的画质档位")
        try:
            job = service.start_download(req.url, quality=req.quality, use_proxy=req.use_proxy)
            return {"code": 200, "job": job.to_dict()}
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @router.get("/status/{job_id}")
    async def api_universal_status(job_id: str):
        job = service.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="下载任务不存在")
        return {"code": 200, "job": job.to_dict()}

    @router.get("/jobs")
    async def api_universal_jobs():
        return {"code": 200, "jobs": service.list_jobs()}

    @router.get("/file/{job_id}")
    async def api_universal_file(job_id: str):
        job = service.get_job(job_id)
        if job is None or not job.file_path or not os.path.isfile(job.file_path):
            raise HTTPException(status_code=404, detail="文件尚未就绪或不存在")
        return FileResponse(
            path=job.file_path,
            filename=job.file_name or os.path.basename(job.file_path),
            media_type="application/octet-stream",
        )

    return router, service
