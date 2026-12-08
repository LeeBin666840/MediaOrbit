"""项目统一路径，所有运行产物都归入仓库根目录的 output。"""

from pathlib import Path

from common.env import load_project_env


load_project_env()


PROJECT_ROOT = Path(__file__).resolve().parents[1]
OUTPUT_ROOT = PROJECT_ROOT / "output"
BROWSER_DATA_ROOT = OUTPUT_ROOT / ".browser_data"
GENERATED_VIDEO_ROOT = OUTPUT_ROOT / "generated_videos"
METADATA_ROOT = OUTPUT_ROOT / "metadata"
LOG_ROOT = OUTPUT_ROOT / "logs"


def browser_data_dir(platform: str) -> Path:
    """返回指定平台的持久化浏览器配置目录。"""
    return BROWSER_DATA_ROOT / platform.lower()
