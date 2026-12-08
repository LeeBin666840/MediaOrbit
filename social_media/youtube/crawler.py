"""
social_media.youtube.crawler
YouTube 频道视频抓取:DrissionPage 扫频道视频链接 → yt-dlp 音画分离下载 → FFmpeg 合成。

日志走 loguru(由 core.adapter 的 capture_logs 接管到 SSE)。
统一入口 run_youtube_scraper 供同目录 adapter.py 调用,签名对齐项目爬虫契约。

依赖:yt-dlp(命令行)、FFmpeg(本仓库 ffmpeg-master-latest-win64-gpl)、本机代理 7890。

yt-dlp --proxy http://127.0.0.1:7890 --ffmpeg-location "<repo>/ffmpeg-master-latest-win64-gpl/.../bin" -f "bestvideo[ext=mp4]+bestaudio[ext=m4a]/best[ext=mp4]/best" --merge-output-format mp4 "https://www.youtube.com/watch?v=XkfvR8OIeio"
"""
import os
import re
import time
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from loguru import logger
import random
from DrissionPage import ChromiumPage, ChromiumOptions
from common.paths import OUTPUT_ROOT, PROJECT_ROOT

# 本机代理与 FFmpeg 路径(用户本地配置)。FFMPEG_BIN 抽常量,避免全文重复硬编码绝对路径。
PROXY = "http://127.0.0.1:7890"
FFMPEG_BIN = os.path.join(
    str(PROJECT_ROOT), "ffmpeg-master-latest-win64-gpl",
    "ffmpeg-master-latest-win64-gpl", "bin",
)
FFMPEG_EXE = os.path.join(FFMPEG_BIN, "ffmpeg.exe")


def get_video_links(dp, channel_url, max_count=5):
    """
    第一阶段:DrissionPage 纯净链接扫描器。
    【终极版】融入抖音验证过的 scroll.to_see() 视窗对齐触发器
    """
    logger.info(f"开始扫描频道: {channel_url}，目标获取 {max_count} 个")
    dp.get(channel_url)
    time.sleep(4)

    video_links = set()
    no_new_data_count = 0  # 防卡死计数器

    while len(video_links) < max_count:
        current_count = len(video_links)

        # 1. 抓取当前页面已经渲染出来的所有视频节点
        elements = dp.eles('css:a#video-title-link') or dp.eles('css:a.shortsLockupViewModelHostEndpoint')

        for ele in elements:
            href = ele.attr('href')
            if href and ('/watch?v=' in href or '/shorts/' in href):
                full_url = href if href.startswith('http') else f"https://www.youtube.com{href}"
                video_links.add(full_url)

                # 达标刹车
                if len(video_links) >= max_count:
                    logger.info(f"🎯 成功达到目标数量: {max_count} 个！")
                    return list(video_links)

        # 2. 检查是否有新数据进账
        if len(video_links) == current_count:
            no_new_data_count += 1
            if no_new_data_count >= 8:  # 容忍度稍微拉高一点，给网络波动留空间
                logger.warning(f"🛑 连续多次探测未发现新视频，判定已到底部。共提取 {len(video_links)} 个。")
                break
        else:
            no_new_data_count = 0
            
        if elements:
            logger.info(f"当前进度: {len(video_links)}/{max_count}，锁定最后节点，执行视窗强拉...")
            try:
                # 强行让浏览器滚到当前抓取到的最后一个视频卡片上
                elements[-1].scroll.to_see()
                # 顺带补一个微小的向下偏移，防止头部被遮挡不触发
                dp.run_js("window.scrollBy(0, 300);")
            except Exception as e:
                logger.debug(f"视窗对齐微调: {e}")
                dp.actions.key_down('PAGE_DOWN').key_up('PAGE_DOWN')
        else:
            # 兜底：如果完全没找到元素，盲按一下
            dp.actions.key_down('PAGE_DOWN').key_up('PAGE_DOWN')

        # 给足页面发送请求和渲染新 DOM 节点的时间
        time.sleep(2.0)

    return list(video_links)


def safe_video_stem(text, max_len=40):
    text = re.sub(r'[\\/:*?"<>|\r\n]+', '', str(text or '')).strip()
    text = re.sub(r'\s+', '_', text).strip('._')
    return text[:max_len]


def build_video_filename(index, video_id, title=''):
    vid = safe_video_stem(video_id or f'vid{index}', 48)
    title = safe_video_stem(title, 40)
    if title and title != vid:
        return f"{int(index):03d}_{vid}_{title}.mp4"
    return f"{int(index):03d}_{vid}.mp4"


def find_existing_video(save_dir, video_id):
    token = safe_video_stem(video_id, 48)
    if not token or not os.path.isdir(save_dir):
        return None
    for name in os.listdir(save_dir):
        if not name.lower().endswith('.mp4') or name.startswith('_'):
            continue
        if re.match(rf'^\d+_{re.escape(token)}(?:_|$)', name[:-4]):
            return os.path.join(save_dir, name)
    return None


def extract_youtube_id(url):
    m = re.search(r'(?:v=|/shorts/|/embed/)([\w-]{11})', url or '')
    if m:
        return m.group(1)
    m = re.search(r'youtu\.be/([\w-]{11})', url or '')
    return m.group(1) if m else ''


def sanitize_filename(name):
    """融合了你的强力正则,彻底清洗文件名,防止 Windows 路径报错"""
    return re.sub(r'[\\/:*?<>|\n ]', '', name).strip()


def get_video_title(video_url):
    """通过 yt-dlp 快速获取真实的视频标题 (带身份验证)"""
    cmd = [
        "yt-dlp",
        "--proxy", PROXY,
        "--ffmpeg-location", FFMPEG_BIN,
        "--retries", "5",
        "--fragment-retries", "5",
        "--get-filename",
        "-o", "%(title)s",
        video_url,
    ]
    try:
        res = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8')
        if res.returncode == 0 and res.stdout:
            return sanitize_filename(res.stdout)
    except Exception as e:
        logger.error(f"获取标题失败: {e}")
    # 兜底命名机制
    return f"youtube_video_{int(time.time())}"


def download_and_mux_manually(video_url, output_dir, index=1):
    """
    第二阶段:硬核手工合成流
    执行音画分离下载,并接入自定义 FFmpeg 命令。
    成功返回最终成片路径,失败返回 None(供上层计数)。
    """
    os.makedirs(output_dir, exist_ok=True)

    vid = extract_youtube_id(video_url) or f'yt{int(time.time())}'
    existing = find_existing_video(output_dir, vid)
    if existing:
        logger.info(f"⏭️ 视频已存在，跳过下载: {os.path.basename(existing)}")
        return existing

    # 1. 提取安全的标题
    title = get_video_title(video_url)
    out_name = build_video_filename(index, vid, title)
    out_path = os.path.join(output_dir, out_name)

    # 临时切片以下划线前缀, index_files 会跳过
    v_path = os.path.join(output_dir, f"_tmp_{vid}.mp4")
    a_path = os.path.join(output_dir, f"_tmp_{vid}.mp3")

    logger.info(f"准备处理: {out_name}")

    # 2. 下载无声纯画面流 (MP4)
    logger.info("正在拉取纯视频流 (请观察终端输出进度)...")
    cmd_video = [
        "yt-dlp",
        "--proxy", PROXY,
        "--ffmpeg-location", FFMPEG_BIN,
        "--retries", "5",
        "--fragment-retries", "5",
        "-f", "bestvideo[ext=mp4]",
        "-o", v_path,
        video_url,
    ]
    subprocess.run(cmd_video)

    # 3. 下载音频流并强制提取为 MP3
    logger.info("🎵 正在拉取并转换音频流(MP3)...")
    cmd_audio = [
        "yt-dlp",
        "--proxy", PROXY,
        "--ffmpeg-location", FFMPEG_BIN,
        "--retries", "5",
        "--fragment-retries", "5",
        "-f", "bestaudio",
        "-x", "--audio-format", "mp3",
        "-o", a_path,
        video_url,
    ]
    subprocess.run(cmd_audio)

    # 4. 执行你的硬核合成命令
    if not (os.path.exists(v_path) and os.path.exists(a_path)):
        logger.error("❌ 音频或视频源文件下载缺失,无法触发合成!(请向上检查 yt-dlp 是否有红色拦截提示)")
        return None

    logger.info("FFmpeg 合成".center(50, "*"))
    mux_cmd = f'"{FFMPEG_EXE}" -i "{v_path}" -i "{a_path}" -c:v copy -c:a aac -strict experimental "{out_path}" -y'
    try:
        process = subprocess.run(mux_cmd, shell=True, capture_output=True, text=True)
        if process.returncode == 0 and os.path.exists(out_path):
            logger.success(f"✅ 合成成功!最终成片: {out_path}")
            # 扫地僧模式:清理临时文件
            os.remove(v_path)
            os.remove(a_path)
            logger.info("临时音视频切片已清理完毕。")
            return out_path
        logger.error(f"❌ FFmpeg 合成失败,错误日志: {process.stderr}")
    except Exception as e:
        logger.error(f"❌ 系统调用 FFmpeg 异常: {e}")
    return None


def run_youtube_scraper(dp, channel_url, output_dir, max_videos=5):
    """
    供 core adapter 调用的统一入口。
    扫描频道视频链接 → 逐个音画分离下载并合成。返回成功合成的视频数。
    日志走 loguru(由 adapter 的 capture_logs 接管到 SSE),故无 emit_log 形参。
    """
    links = get_video_links(dp, channel_url, max_count=max_videos)
    logger.info(f"成功拔取 {len(links)} 个链接!移交下载流水线...")

    count = 0
    for item in links:
        # 防护机制:确保扔给终端的一定是纯字符串 URL
        real_url = item.get("链接") if isinstance(item, dict) else item
        if not real_url:
            continue
        if download_and_mux_manually(real_url, output_dir, index=count + 1):
            count += 1
        time.sleep(random.randint(10, 20))
    return count


if __name__ == "__main__":
    # 独立运行 demo:自建浏览器,扫描指定频道并下载合成。
    co = ChromiumOptions()
    if PROXY and PROXY.lower() != "direct":
        co.set_proxy(PROXY)
    # core 框架会使用 output/.browser_data/youtube 的独立登录态目录。
    browser = ChromiumPage(co)

    target_channel = "https://www.youtube.com/@wested_arin9089/videos"
    match = re.search(r'@([\w.-]+)', target_channel)
    channel = match.group(1) if match else "unknown_channel"
    out_dir = str(OUTPUT_ROOT / "youtube.com" / channel)

    count = run_youtube_scraper(browser, target_channel, out_dir, max_videos=5)
    logger.info(f"全部完成,共合成 {count} 个视频 → {out_dir}")
