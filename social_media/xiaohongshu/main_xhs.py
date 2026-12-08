
# =====================================================================
# [待废弃] 小红书爬虫已整合进 core（统一控制台 :9001）。
# 请改用：python -m core.app  →  浏览器访问 http://localhost:9001/xhs
# 本文件暂保留以兼容旧流程，后续将下线，不再新增功能。
# =====================================================================
from pathlib import Path
import sys
import os
import queue
import threading
import json
import socket
import shutil
import asyncio

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.responses import HTMLResponse, StreamingResponse, FileResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from DrissionPage import ChromiumPage, ChromiumOptions
from loguru import logger
from common.paths import OUTPUT_ROOT, browser_data_dir
from social_media.xiaohongshu.crawler import run_xiaohongshu_scraper
from contextlib import asynccontextmanager

# ================= 1. 目录与浏览器初始化 =================
PLATFORM_DIR = Path(__file__).resolve().parent
OUTPUT_DIR = str(OUTPUT_ROOT / "xiaohongshu")
BROWSER_DATA_DIR = browser_data_dir("xiaohongshu")
if not os.path.exists(OUTPUT_DIR):
    os.makedirs(OUTPUT_DIR)

dp = None

def init_browser():
    """初始化全局唯一的 Chromium 浏览器，并保留登录状态"""
    global dp
    logger.info("正在启动全局唯一 Chromium 浏览器...")
    co = ChromiumOptions()
    co.set_user_data_path(str(BROWSER_DATA_DIR))
    dp = ChromiumPage(co)
    dp.get('https://www.xiaohongshu.com')
    logger.info("✅ 浏览器已就绪！如果界面未登录，请在弹出的浏览器中手动扫码登录。")

# --- 生命周期管理器 ---
@asynccontextmanager
async def lifespan(app: FastAPI):
    init_browser()
    yield

# ================= 2. 核心 App 实例化 (仅此一次) =================
# 在这里一次性带上 lifespan 创建 app
app = FastAPI(lifespan=lifespan)

# 紧接着挂载模板和静态文件
templates = Jinja2Templates(directory=str(PLATFORM_DIR / "templates"))
app.mount("/outputs", StaticFiles(directory=OUTPUT_DIR), name="outputs")

# ================= 3. 状态与日志双队列机制 =================
status_queue = queue.Queue()
log_queue = queue.Queue(maxsize=3000)


def emit_status(keyword: str, status: str, message: str = "", count: int = 0):
    """向前端推送任务状态"""
    status_queue.put_nowait({
        "type": "status",
        "data": {"url": keyword, "status": status, "message": message, "count": count}
    })


def emit_log(level: str, msg: str):
    """向前端推送实时滚动日志，并打印在服务端控制台"""
    try:
        # 如果队列满了，丢弃最老的一条
        if log_queue.full():
            log_queue.get_nowait()
        log_queue.put_nowait({
            "type": "log",
            "data": {"msg": f"[{level}] {msg}"}
        })
    except Exception:
        pass

    # 服务端黑框同步打印
    if level == "ERROR":
        logger.error(msg)
    elif level == "WARNING":
        logger.warning(msg)
    else:
        logger.info(msg)


# ================= 3. 打包下载与自动清理 =================
def remove_tmp_zip(filepath: str):
    """后台任务：当运营下载完 ZIP 后，自动把 ZIP 删掉保护硬盘"""
    if os.path.exists(filepath):
        os.remove(filepath)
        logger.info(f"♻️ 临时压缩包已自动清理: {filepath}")


@app.get("/api/download/{keyword}")
async def download_keyword_images(keyword: str, background_tasks: BackgroundTasks):
    folder_path = os.path.join(OUTPUT_DIR, keyword)
    zip_filename = f"{keyword}_images"
    zip_file_path = os.path.join(OUTPUT_DIR, f"{zip_filename}.zip")

    if not os.path.exists(folder_path):
        return {"code": 404, "msg": "找不到该关键词的图片目录"}

    # 执行打包操作
    logger.info(f"📦 正在为运营打包关键词图片: {keyword} ...")
    shutil.make_archive(os.path.join(OUTPUT_DIR, zip_filename), 'zip', folder_path)

    # 注册后台清理任务
    background_tasks.add_task(remove_tmp_zip, zip_file_path)

    return FileResponse(
        path=zip_file_path,
        filename=f"{keyword}_小红书图包.zip",
        media_type="application/zip"
    )


# ================= 4. 后台排队调度器 =================
class ScrapeRequest(BaseModel):
    urls: list[str]
    max_images: int = 200  # 默认抓取200张图


def batch_runner(keywords_list: list[str], max_images: int):
    """按顺序串行执行前端提交的关键词，防止浏览器崩溃"""
    for kw in keywords_list:
        emit_status(kw, "pending", "排队中...")

    for index, keyword in enumerate(keywords_list, start=1):
        emit_status(keyword, "running", f"正在抓取 (目标: {max_images}张)...")

        save_path = os.path.join(OUTPUT_DIR, keyword)
        if not os.path.exists(save_path):
            os.makedirs(save_path)

        try:
            # 核心改动：把 max_images 传给核心爬虫函数
            count = run_xiaohongshu_scraper(dp, keyword, save_path, emit_log, max_images)
            emit_status(keyword, "success", "采集完成", count)

        except Exception as e:
            emit_log("ERROR", f"关键词 [{keyword}] 发生致命异常: {e}")
            # 即使中断，也统计已抓取数量，提供给前端下载
            count = len(
                [n for n in os.listdir(save_path) if os.path.isfile(os.path.join(save_path, n))]) if os.path.exists(
                save_path) else 0
            emit_status(keyword, "error", "已中断(可提取现有图片)", count)

    emit_status("ALL", "finished", "全部任务结束")


# ================= 5. FastAPI 接口路由 =================
@app.get("/", response_class=HTMLResponse)
async def read_index(request: Request):
    return templates.TemplateResponse("index_xhs.html", {"request": request})


@app.post("/api/start_task")
async def start_task(req: ScrapeRequest):
    # 清洗传进来的关键词
    valid_kws = [k.strip() for k in req.urls if k.strip()]
    if not valid_kws:
        return {"code": 400, "msg": "请输入至少一个有效的关键词"}

    # 开启一条独立线程跑队列任务，避免阻塞 FastAPI 主进程
    threading.Thread(target=batch_runner, args=(valid_kws, req.max_images)).start()

    return {"code": 200, "msg": "任务已加入浏览器处理队列"}


@app.get("/api/stream_events")
async def stream_events():
    """SSE 服务器推送端点"""

    async def event_generator():
        while True:
            # 状态更新绝对优先
            if not status_queue.empty():
                yield f"data: {json.dumps(status_queue.get())}\n\n"
            # 日志更新其次
            elif not log_queue.empty():
                yield f"data: {json.dumps(log_queue.get())}\n\n"
            else:
                await asyncio.sleep(0.05)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# ================= 启动主函数 =================
if __name__ == "__main__":
    import uvicorn


    # 自动获取本机局域网 IP
    def get_host_ip():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(('8.8.8.8', 80))
            ip = s.getsockname()[0]
        except Exception:
            ip = "127.0.0.1"
        finally:
            s.close()
        return ip


    local_ip = get_host_ip()
    print(f"👉 访问链接: http://{local_ip}:8080")
    print("=" * 60 + "\n")
    uvicorn.run(app, host="0.0.0.0", port=8080)
