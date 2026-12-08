"""使用 yt-dlp 下载 X/Twitter 单条视频。"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loguru import logger
from common.paths import OUTPUT_ROOT, PROJECT_ROOT


DEFAULT_OUTPUT_DIR = OUTPUT_ROOT / "twitter.com"
DEFAULT_PROXY = "http://127.0.0.1:7890"
TWITTER_HOSTS = {"twitter.com", "www.twitter.com", "x.com", "www.x.com", "mobile.twitter.com"}


def extract_twitter_identity(tweet_url: str) -> tuple[str, str]:
    """返回 (账号, tweet_id)，并拒绝非 Twitter/X 的链接。"""
    parsed = urlparse(tweet_url.strip())
    if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() not in TWITTER_HOSTS:
        raise ValueError("请输入有效的 X/Twitter 视频链接。")

    match = re.search(r"^/([^/]+)/status/(\d+)", parsed.path)
    if not match:
        raise ValueError("链接必须是包含 /账号/status/数字ID 的推文地址。")
    return match.group(1).lstrip("@"), match.group(2)


def _yt_dlp_command() -> list[str]:
    executable = shutil.which("yt-dlp")
    if executable:
        return [executable]
    return [sys.executable, "-m", "yt_dlp"]


def _ffmpeg_location() -> str | None:
    configured = os.getenv("FFMPEG_LOCATION", "").strip()
    if configured:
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


def download_twitter_video(
    tweet_url: str,
    output_dir: str | os.PathLike[str] | None = None,
    proxy: str | None = None,
    cookies_file: str | os.PathLike[str] | None = None,
) -> list[Path]:
    """下载一条推文内的视频，成功时返回最终媒体文件路径。"""
    owner, tweet_id = extract_twitter_identity(tweet_url)
    target_dir = Path(output_dir) if output_dir else DEFAULT_OUTPUT_DIR / owner / tweet_id
    target_dir.mkdir(parents=True, exist_ok=True)

    if proxy is None:
        proxy = os.getenv("TWITTER_PROXY", DEFAULT_PROXY).strip()
    if cookies_file is None:
        cookies_file = os.getenv("TWITTER_COOKIES", "").strip() or None

    logger.info(f"🚀 开始抓取 X/Twitter 视频: {tweet_url}")
    command = [
        *_yt_dlp_command(),
        "--no-playlist",
        "--retries", "5",
        "--fragment-retries", "5",
        "--windows-filenames",
        "--print", "after_move:filepath",
        "-f", "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best",
        "--merge-output-format", "mp4",
        "-o", str(target_dir / "%(id)s_%(title).80B.%(ext)s"),
    ]
    if proxy:
        command.extend(["--proxy", proxy])
    ffmpeg_location = _ffmpeg_location()
    if ffmpeg_location:
        command.extend(["--ffmpeg-location", ffmpeg_location])
    if cookies_file:
        cookie_path = Path(cookies_file).expanduser()
        if not cookie_path.is_file():
            raise FileNotFoundError(f"Twitter Cookie 文件不存在: {cookie_path}")
        command.extend(["--cookies", str(cookie_path)])
    command.append(tweet_url)

    try:
        result = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
        )
    except OSError as error:
        raise RuntimeError(f"无法启动 yt-dlp: {error}") from error

    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "未知错误").strip()[-1600:]
        raise RuntimeError(f"X/Twitter 抓取失败: {detail}")

    paths: list[Path] = []
    for line in result.stdout.splitlines():
        candidate = Path(line.strip().strip('"'))
        if candidate.is_file() and candidate not in paths:
            paths.append(candidate)

    if not paths:
        paths = sorted(
            (
                path
                for path in target_dir.iterdir()
                if path.is_file() and path.suffix.lower() in {".mp4", ".mov", ".mkv"}
            ),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
    if not paths:
        raise RuntimeError("yt-dlp 已结束，但目标目录中没有找到视频文件。")

    logger.success(f"✅ X/Twitter 视频下载成功: {paths[0]}")
    return paths


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="下载 X/Twitter 单条视频")
    parser.add_argument("url", help="形如 https://x.com/user/status/123 的推文链接")
    parser.add_argument("--output-dir", help="自定义保存目录；默认写入 output/twitter.com/<账号>/<推文ID>")
    args = parser.parse_args()
    for downloaded in download_twitter_video(args.url, args.output_dir):
        print(downloaded)
