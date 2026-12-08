# 轻量版：只收集 YouTube 视频直链（必须音画一体）+ 标题 + 封面，不下载视频
# 原理：YouTube DASH 流音画分离，但 itag 18/22 等 progressive mp4 自带音频
import os
import json
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loguru import logger
from common.paths import METADATA_ROOT

PROXY = "http://127.0.0.1:7890"
OUT_FILE = METADATA_ROOT / "youtube_videos.json"

CHANNEL_URL = "https://www.youtube.com/@Gossip.Goblin/shorts"
MAX_VIDEOS = 15


def run_yt_dlp(args, timeout=120):
    res = subprocess.run(
        ["yt-dlp", "--proxy", PROXY, *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=timeout,
    )
    return res


def pick_progressive_url(info):
    """从视频信息里挑一个音画一体的 mp4 直链（优先低码率，卡片预览够用）"""
    candidates = [
        f
        for f in info.get("formats", [])
        if f.get("vcodec") not in (None, "none")
        and f.get("acodec") not in (None, "none")
        and f.get("ext") == "mp4"
        and f.get("url")
    ]
    if not candidates:
        return None
    # 分辨率从低到高排，取最小的一个（预览卡片不需要高清）
    candidates.sort(key=lambda f: (f.get("height") or 9999, f.get("tbr") or 9999))
    return candidates[0]["url"]


def main():
    # 1. 列出频道视频（flat 模式，快）
    logger.info(f"扫描频道: {CHANNEL_URL}")
    res = run_yt_dlp(
        [
            "--flat-playlist",
            "--dump-single-json",
            "--playlist-end",
            str(MAX_VIDEOS),
            CHANNEL_URL,
        ]
    )
    if res.returncode != 0:
        logger.error(f"频道扫描失败: {res.stderr[:500]}")
        return
    playlist = json.loads(res.stdout)
    entries = playlist.get("entries", [])
    logger.info(f"频道返回 {len(entries)} 个视频，逐个解析直链...")

    videos = []
    for entry in entries:
        if len(videos) >= MAX_VIDEOS:
            break
        vid = entry.get("id")
        if not vid:
            continue
        watch_url = f"https://www.youtube.com/watch?v={vid}"

        # 2. 拿完整格式信息
        res = run_yt_dlp(["-j", "--no-playlist", watch_url])
        if res.returncode != 0:
            logger.warning(f"跳过 {vid}: 解析失败")
            continue
        info = json.loads(res.stdout)

        direct_url = pick_progressive_url(info)
        if not direct_url:
            logger.warning(f"跳过 {vid}: 没有音画一体的链接")
            continue

        videos.append(
            {
                "aweme_id": vid,
                "title": (info.get("title") or entry.get("title") or "").strip(),
                "author": info.get("channel") or info.get("uploader") or "",
                "video_url": direct_url,
                "cover": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                "source_url": watch_url,
            }
        )
        logger.info(f"✅ [{len(videos)}/{MAX_VIDEOS}] {videos[-1]['title'][:40]}")

    OUT_FILE.parent.mkdir(parents=True, exist_ok=True)
    with open(OUT_FILE, "w", encoding="utf-8") as f:
        json.dump(videos, f, ensure_ascii=False, indent=2)
    logger.success(f"共收集 {len(videos)} 条（全部音画一体），已写入 {OUT_FILE}")


if __name__ == "__main__":
    main()
