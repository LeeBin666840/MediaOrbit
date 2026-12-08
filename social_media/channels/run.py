"""微信视频号 个人入口：编辑 CONFIG 后在 PyCharm 运行，或 python run.py --help。"""
from pathlib import Path
import sys

# 只填采集参数，不要在代码中填写 Cookie、Token 或密码（使用根目录 .env）。
CONFIG = {
    "inputs": [],  # creator：任意标记或视频号助手链接；search：关键词过滤；detail：作品 objectId；示例输入不自动执行
    "mode": "creator",
    "login_type": "browser_profile",
    "max_items": 20,
    "include_comments": False,
    "include_sub_comments": False,
    "options": {},  # 可用选项运行 --list-modes 查看；CLI --options 整体覆盖
}

# 支持从本目录、项目根目录、PyCharm 或任意工作目录直接运行。
if __package__ in {None, ""}:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from social_media.standalone import main


if __name__ == "__main__":
    raise SystemExit(main("channels", CONFIG))
