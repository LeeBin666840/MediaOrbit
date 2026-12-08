# 各平台独立运行指南

除 Instagram 提供独立的 `dp_ins.py` 外，其余 12 个平台均提供统一风格的 `run.py` 入口。无需启动 Web 控制台（`core/app.py`）即可直接在 IDE 或命令行执行采集。独立入口复用项目内的平台适配器与公共模块，需在完整的 MediaOrbit 仓库环境中运行。

## 方式一：PyCharm / IDE 直接运行

1. 确认项目解释器已指向本仓库的 `.venv`。
2. 打开目标平台的 `run.py`，修改顶部 `CONFIG` 字典中的 `inputs`、`mode`、`max_items` 等字段。
3. 直接运行该文件。Cookie、Token 等凭据统一配置在**仓库根目录 `.env`** 或系统环境变量中，切勿写入代码或命令行历史。

以 `twitter/run.py` 为例：

```python
CONFIG = {
    "inputs": ["AI"],
    "mode": "search",
    "login_type": "cookie",
    "max_items": 20,
    "include_comments": False,
    "include_sub_comments": False,
    "options": {},
}
```

默认 `inputs` 为空列表，直接运行只会输出帮助信息，不会自动发起采集。不同平台的默认模式与登录方式各有差异，请以各文件顶部注释及 `--list-modes` 输出为准。`public` 模式不保证目标平台所有接口都免登录，遇到访问限制时请按平台要求配置 Cookie 或浏览器登录态。

## 方式二：命令行运行

在项目根目录激活虚拟环境后执行：

```powershell
# 查看平台能力、支持的登录方式与可用 options（不采集）
python social_media/twitter/run.py --list-modes

# 仅校验参数与目标，不启动浏览器、不联网、不写入结果
python social_media/twitter/run.py "AI" --max-items 10 --dry-run

# 去掉 --dry-run 后开始实际采集
python social_media/twitter/run.py "AI" --max-items 10

# 也支持以模块方式运行
python -m social_media.twitter.run "AI" --dry-run
```

命令行显式传入的参数会覆盖 `CONFIG` 中对应的默认值：

- 位置参数会覆盖 `CONFIG["inputs"]`。
- `--input-file` 按 UTF-8 每行读取一个目标，可与位置参数合并（自动跳过空行并去重）；提供该参数时不再使用 `CONFIG["inputs"]`。
- 相对路径的输入清单或 `cookie_file` 以当前工作目录为准；`.env` 与 `output/` 目录始终按仓库根目录定位。

常用示例（请将中文占位符替换为真实链接）：

```powershell
python social_media/bilibili/run.py "摄影" --max-items 10
python social_media/twitter/run.py --input-file ./my_inputs.txt --mode creator
python social_media/tiktok/run.py "https://www.tiktok.com/@账号/video/视频ID" --mode detail --comments
python social_media/douyin/run.py "https://www.douyin.com/video/视频ID" --mode detail --comments
```

- `--options '{"max_comments": 50}'` 会**整体替换** `CONFIG["options"]`（在 Windows 终端不方便转义 JSON 引号时，可直接编辑脚本中的 `CONFIG["options"]`）。
- `--comments` / `--no-comments` 与 `--sub-comments` / `--no-sub-comments` 用于覆盖评论与二级回复开关。

## 平台入口与采集模式

| 目录 / 入口 | 平台 | 支持模式与说明 |
| --- | --- | --- |
| `xiaohongshu/run.py` | 小红书 | `search` 搜索、`detail` 笔记与评论、`creator` 作者主页 |
| `douyin/run.py` | 抖音 | `search` 视频搜索、`user_search` 用户搜索、`live_search` 直播搜索、`creator` 主页、`detail` 评论、`live` 直播间/商品/事件 |
| `bilibili/run.py` | 哔哩哔哩 | `search` 搜索、`detail` 视频、`creator` UP 主、`popular` 热门、`live` 直播 |
| `kuaishou/run.py` | 快手 | `search`、`detail`、`creator`，支持评论与回复 |
| `weibo/run.py` | 微博 | `search`、`detail`、`creator`，支持评论、回复及可选媒体下载 |
| `zhihu/run.py` | 知乎 | `search`、`detail`、`creator`，支持评论与回复 |
| `tieba/run.py` | 百度贴吧 | `search`、`detail`、`creator`，支持评论与回复 |
| `channels/run.py` | 微信视频号 | `creator` 创作者作品、`search` 关键词过滤、`detail` 作品与评论 |
| `tiktok/run.py` | TikTok | 默认 `api_cookie`（无需浏览器，读取作品、直链与一级评论）；高级 `api_session` 支持二级回复，详见 [tiktok/README.md](tiktok/README.md) |
| `twitter/run.py` | X / Twitter | `search` 搜索、`detail` 推文、`creator` 作者，支持评论与回复 |
| `youtube/run.py` | YouTube | `creator` 频道视频 |
| `facebook/run.py` | Facebook | `detail` Reel/视频、`creator` 主页/Reels |
| `instagram/dp_ins.py` | Instagram | DrissionPage 主页抓图脚本（独立于统一 `run.py` 封装） |

### 模式与计数说明

- 准确能力清单以各平台 `--list-modes` 输出为准。趋势监测、链接提取、X 发帖等专用功能分别由对应模块或 Web 控制台提供，不混入普通采集模式。
- 小红书、抖音及 TikTok 浏览器路线的评论采集仅支持单条 `detail` 模式；抖音与 TikTok 浏览器路线的 `detail` 模式需开启一级评论。
- TikTok `api_session` 支持单视频详情/评论采集，也支持在 `creator` 模式下逐条抓取评论和回复（请求次数会相应增加）。
- 对具备链接识别规则的平台，入口会自动校正模式并在 `--dry-run` 预览中展示，建议正式采集前先试运行。
- `max_items` 表示目标采集量，并非所有平台统一的下载硬上限（例如 Instagram 抓取接口不接收该限制，抖音评论接口采用全量翻页）。不同平台的返回计数可能分别对应文件数、内容数或评论数，请以摘要日志为准。

## 日志、结果与并发控制

- **数据共享**：采集到的内容、媒体文件与索引统一写入 `output/`，可在 Web 控制台的数据页直接查看与导出。媒体子目录按各平台规则划分（如 `output/tiktok.com/`）。
- **独立日志与摘要**：每次独立运行会生成 `output/logs/standalone/<平台>/<时间>_<任务ID>.log` 及同名 JSON 摘要，记录每个输入的模式、计数以及完成/空结果/失败状态。
- **日志分级与脱敏**：控制台输出 `INFO` 及以上日志，日志文件同时保留 `DEBUG` 信息；日志会自动脱敏已知环境凭据与常见 URL Token。仍请将整个 `output/` 视为私有数据，切勿公开或提交到仓库。
- **明细展示**：入库内容会输出标题、正文/简介、链接、作者、ID、指标与媒体状态（单字段超过 3000 字符会自动截断）；未下载的远程媒体标注为“未下载，仅记录远程信息”。摘要中的 `logged_records` 为去重后的明细记录条数。
- **任务列表区分**：独立 CLI 任务不进入 Web 控制台的任务队列，执行记录查看上述日志文件与 JSON 摘要；底层的数据库内容与媒体索引与 Web 控制台共享。
- **退出码约定**：全部成功且有结果为 `0`；失败、部分完成或全部空结果为 `1`；参数/依赖/启动错误为 `2`；`Ctrl+C` 中断为 `130`；空输入仅打印帮助为 `0`。
- **中断与锁保护**：`Ctrl+C` 会尽量落盘已采集数据并写入取消状态。同一平台的多个独立入口通过进程锁互斥运行；**该进程锁不覆盖 Web 控制台任务**，请勿在 Web 控制台和命令行同时运行同一平台的浏览器采集，以免造成浏览器 Profile 冲突。任务结束后不会强行关闭共享浏览器窗口，可按需手动关闭。

## 抖音账号操作

`douyin/run.py` 支持单目标的 `like`、`favorite`、`comment`、`direct_message`、`live_chat` 账号互动模式，使用前必须同时满足以下安全条件：

1. 仅指定单个目标；
2. 使用 `browser_profile` 登录态且关闭评论采集；
3. 在本次命令行或 IDE 运行参数中显式传入 `--confirm-write`（仅修改代码字段不会生效）。

发送文本通过 `CONFIG["options"]["action_text"]` 配置，不建议放入命令历史；该正文仅用于当次执行，不写入任务摘要且不自动重试。正式执行前请先使用 `--dry-run` 核对目标与模式，避免将 `--confirm-write` 长期保留在默认运行配置中。

## 依赖与排错

- 遇到 `ModuleNotFoundError` 时，请先检查 IDE 或终端是否使用了本项目的 `.venv`，并确认已安装根目录 `requirements.txt`。
- 浏览器驱动、FFmpeg、代理与登录态要求因平台而异，无需为单个平台安装全部可选扩展依赖。
- `--help`、`--list-modes` 与 `--dry-run` 仅做参数与入口校验，不验证上游网络连通性、Cookie 有效性或风控状态。
