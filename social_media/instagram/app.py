# =====================================================================
# [待废弃] Instagram 爬虫已整合进 core（统一控制台 :9001）。
# 请改用：python -m core.app  →  浏览器访问 http://localhost:9001/ins
# 本文件暂保留以兼容旧流程，后续将下线，不再新增功能。
# =====================================================================
import asyncio
import queue
import threading
import json
import os
import re
import socket
import shutil
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fastapi import FastAPI, Request, BackgroundTasks
from fastapi.responses import HTMLResponse, StreamingResponse, FileResponse
from fastapi.templating import Jinja2Templates
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from loguru import logger
from common.paths import OUTPUT_ROOT

# 导入你的抓取逻辑
from social_media.instagram.crawler import run_instagram_scraper

app = FastAPI()
PLATFORM_DIR = os.path.dirname(os.path.abspath(__file__))
templates = Jinja2Templates(directory=os.path.join(PLATFORM_DIR, "templates"))

OUTPUT_DIR = str(OUTPUT_ROOT / "instagram.com")
if not os.path.exists(OUTPUT_DIR):
    os.makedirs(OUTPUT_DIR)

# 挂载目录，供运营直接在线预览图片
app.mount("/outputs", StaticFiles(directory=OUTPUT_DIR), name="outputs")

# ================= 状态与日志双队列 =================
status_queue = queue.Queue()
log_queue = queue.Queue(maxsize=3000)

def emit_status(url: str, status: str, message: str = "", count: int = 0):
    status_queue.put_nowait({
        "type": "status",
        "data": {"url": url, "status": status, "message": message, "count": count}
    })

def queue_sink(message):
    try:
        if log_queue.full(): log_queue.get_nowait()
        log_queue.put_nowait({"type": "log", "data": {"msg": message.strip()}})
    except Exception: pass

logger.add(queue_sink, format="{time:HH:mm:ss} | {level} | {message}")

# ================= 核心功能：下载并自动清理 =================
def remove_tmp_zip(filepath: str):
    """后台任务：下载完成后删除压缩包，保护硬盘空间"""
    if os.path.exists(filepath):
        os.remove(filepath)
        logger.info(f"♻️ 临时压缩包已自动清理: {filepath}")

@app.get("/api/download/{username}")
async def download_account_images(username: str, background_tasks: BackgroundTasks):
    folder_path = os.path.join(OUTPUT_DIR, username)
    zip_filename = f"{username}_images"
    zip_file_path = os.path.join(OUTPUT_DIR, f"{zip_filename}.zip")

    if not os.path.exists(folder_path):
        return {"code": 404, "msg": "目录不存在"}

    # 执行打包操作
    logger.info(f"📦 正在为运营打包账号: {username} ...")
    shutil.make_archive(os.path.join(OUTPUT_DIR, zip_filename), 'zip', folder_path)

    # 注册后台任务：发送文件后删除它
    background_tasks.add_task(remove_tmp_zip, zip_file_path)

    return FileResponse(
        path=zip_file_path,
        filename=f"{username}_高清图包.zip",
        media_type="application/zip"
    )

# ================= 任务调度 =================
class ScrapeBatchRequest(BaseModel):
    urls: list[str]

def batch_runner(urls_list: list[str]):
    for url in urls_list:
        emit_status(url, "pending", "排队中...")

    for index, url in enumerate(urls_list, start=1):
        match = re.search(r'instagram\.com/([^/?#]+)', url)
        username = match.group(1) if match else "unknown"
        emit_status(url, "running", f"正在抓取...")

        try:
            run_instagram_scraper(url)
            save_path = os.path.join(OUTPUT_DIR, username)
            downloaded_count = len(
                [n for n in os.listdir(save_path) if os.path.isfile(os.path.join(save_path, n))]) if os.path.exists(
                save_path) else 0
            emit_status(url, "success", "抓取完成", downloaded_count)

        except Exception as e:
            logger.error(f"抓取 {url} 中断: {e}")
            save_path = os.path.join(OUTPUT_DIR, username)
            downloaded_count = len(
                [n for n in os.listdir(save_path) if os.path.isfile(os.path.join(save_path, n))]) if os.path.exists(
                save_path) else 0

            # 把状态发给前端，并附带已抓取的数量
            emit_status(url, "error", "已中断(可提取现有图片)", downloaded_count)

    emit_status("ALL", "finished", "全部任务结束")

@app.get("/", response_class=HTMLResponse)
async def read_index(request: Request):
    return templates.TemplateResponse("index.html", {"request": request})

@app.post("/api/start_task")
async def start_task(req: ScrapeBatchRequest):
    valid_urls = [u.strip() for u in req.urls if "instagram.com" in u.strip()]
    threading.Thread(target=batch_runner, args=(valid_urls,)).start()
    return {"code": 200, "msg": "启动成功"}

@app.get("/api/stream_events")
async def stream_events():
    async def event_generator():
        while True:
            if not status_queue.empty():
                yield f"data: {json.dumps(status_queue.get())}\n\n"
            elif not log_queue.empty():
                yield f"data: {json.dumps(log_queue.get())}\n\n"
            else:
                await asyncio.sleep(0.05)
    return StreamingResponse(event_generator(), media_type="text/event-stream")

if __name__ == "__main__":
    import uvicorn
    def get_host_ip():
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.connect(('8.8.8.8', 80))
            ip = s.getsockname()[0]
        except Exception: ip = "127.0.0.1"
        finally: s.close()
        return ip

    local_ip = get_host_ip()
    print(f"👉 访问链接: http://{local_ip}:8000")
    uvicorn.run(app, host="0.0.0.0", port=8000)
