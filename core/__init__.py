"""
core — 轻量爬虫骨架 + 统一控制台

借鉴 Visual_MediaCrawler 的「契约分层 + 工厂 + 策略 + task 生命周期 + 数据展示」思想，
使用 SQLite 保存任务和内容，按平台懒加载浏览器或隔离 API 子进程。

把项目根加入 sys.path，使 `from setting import ...` 与 `from core.xxx import ...`
都能在任意入口下生效（仅使用 MediaOrbit 项目根目录）。
"""
import sys
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))
