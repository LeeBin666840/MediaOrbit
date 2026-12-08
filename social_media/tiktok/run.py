"""TikTok 个人入口：编辑 CONFIG 后在 PyCharm 运行，或 python run.py --help。"""
from pathlib import Path
import sys

# 只填采集参数，不要在代码中填写 Cookie、Token 或密码（使用根目录 .env）。
CONFIG = {
    "inputs": [],  # detail：视频链接；creator：用户主页链接；示例输入不自动执行
    "mode": "detail",
    "login_type": "api_cookie",  # 默认逆向 API，读取 .env 中的 Cookie，不启动浏览器
    "max_items": 20,  # detail: 评论上限（另保存 1 条视频）；creator: 作品上限
    "include_comments": True,
    "include_sub_comments": False,  # api_session 支持；回复也计入 max_items 总上限
    "options": {"page_size": 20, "max_pages": 20, "max_replies": 20, "max_comments": 20},
}

# 支持从本目录、项目根目录、PyCharm 或任意工作目录直接运行。
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from social_media.standalone import main


if __name__ == "__main__":
    raise SystemExit(main("tiktok", CONFIG))
