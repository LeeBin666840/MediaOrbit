# MediaOrbit

多平台社媒数据采集与管理平台。支持 13 个主流海内外社媒平台，内置统一 FastAPI Web 控制台、各平台独立 CLI 入口、统一 SQLite 内容与任务仓库、通用媒体下载器、X（Twitter）趋势监控与发布、以及带人工确认保护的账号操作能力。

## 核心特性

- **13 个平台覆盖**：
  - 国内平台：小红书、抖音、哔哩哔哩、快手、微博、知乎、百度贴吧、微信视频号
  - 海外平台：TikTok、X / Twitter、YouTube、Instagram、Facebook
- **双模式运行**：既可以通过统一 Web 控制台管理任务与浏览数据，也可以直接运行各平台独立的 `run.py`（支持 IDE 直接运行或命令行参数）。
- **统一数据与媒体管理**：作品、作者、评论、媒体索引与任务状态统一落盘至 `output/`，支持预览、检索与导出。
- **内置安全边界**：凭据通过 `.env` 或系统环境变量管理且日志自动脱敏；发帖、点赞、评论、私信等写操作强制要求显式确认。
- **灵活代理与工具链**：支持本地代理（HTTP/HTTPS）、按平台单独配置代理，以及可选 Redis 代理池；附带 `a_bogus/` 抖音签名与评论分析工具。

## 快速开始

### 1. 环境准备

- **Python 3.13**（推荐使用 `uv` 创建虚拟环境）
- **Node.js**：用于部分平台的 JS 签名计算及 `yt-dlp` 解析
- **FFmpeg**：用于音视频合并与转码（安装到系统 `PATH`，或在 `.env` 中配置 `FFMPEG_LOCATION`）
- **Chrome / Edge 或 Playwright 浏览器**：用于需要浏览器会话的采集模式

### 2. 安装依赖与初始化配置

```powershell
git clone <your-repo-url> MediaOrbit
cd MediaOrbit

# 创建虚拟环境并安装核心依赖
uv venv --python 3.13
uv pip install -r requirements.txt

# 可选：启用 TikTok 逆向 API 路线（api_cookie / api_session）
uv pip install -r social_media/tiktok/requirements-api.txt

# 可选：运行 a_bogus/评论分析.py 时按需安装
# uv pip install jieba matplotlib wordcloud

# 复制配置模板并按需填写本机 Cookie 与代理（.env 已被 Git 忽略，切勿提交）
Copy-Item .env.example .env
```

### 3. 启动 Web 控制台

```powershell
.venv\Scripts\python.exe -m core.app
```

启动后在浏览器访问 `http://127.0.0.1:9000`。若使用 PyCharm，请将项目解释器设置为 `.venv/Scripts/python.exe`。

### 4. 独立命令行运行与离线检查

```powershell
# 查看指定平台支持的采集模式与登录方式
.venv\Scripts\python.exe social_media/twitter/run.py --list-modes

# 仅校验参数与目标，不启动采集
.venv\Scripts\python.exe social_media/twitter/run.py "AI" --dry-run

# 运行离线单元测试（无需网络或真实 Cookie）
.venv\Scripts\python.exe tools/test_offline.py
.venv\Scripts\python.exe -m unittest discover -s tests -p test_project_isolation.py -v
```

更多平台入口、模式说明及参数用法详见 [social_media/README.md](social_media/README.md)；TikTok 逆向 API 后端与会话准备详见 [TikTok 使用说明](social_media/tiktok/README.md)。

## 项目结构与数据目录

```text
MediaOrbit/
├── core/                  # FastAPI Web 控制台、任务调度、统一仓库与通用下载器
├── social_media/          # 13 个社媒平台适配器、采集器与独立入口
├── common/                # 环境变量加载、路径约定、日志与公共工具
├── proxy_pool/            # 可选 Redis / 拨号代理池管理
├── a_bogus/               # 抖音 a_bogus 签名与评论分析工具脚本
├── tests/                 # 离线单元测试
├── tools/                 # 测试辅助脚本
├── setting.py             # 本地网络与代理配置入口
├── .env.example           # 环境变量模板
└── requirements.txt       # 核心 Python 依赖
```

- **配置优先级**：系统环境变量优先于根目录 `.env`；`.env` 仅存放本机私有凭据，已在 `.gitignore` 中忽略。
- **运行数据目录**：所有采集媒体、日志、浏览器登录资料与 SQLite 数据库（`output/state/crawler.db`）默认写入 `output/`，首次启动自动初始化，已在 `.gitignore` 中忽略。
- **TikTok 可选后端**：如需使用 TikTok `api_cookie` / `api_session` 模式，按 [social_media/tiktok/README.md](social_media/tiktok/README.md) 将指定版本的参考仓库准备至 `output/reference-tiktokapis-20261023`（同样被 Git 忽略）。
- **测试边界**：离线测试仅验证代码逻辑、入口与本地模拟交互，不代表目标平台接口、Cookie 或真实网络环境可用。

## 特别声明

本代码仅供学习和研究目的使用。使用者应遵守以下原则：

1. 不得用于任何商业用途。
2. 使用时应遵守目标平台的使用条款和 `robots.txt` 规则。
3. 不得进行大规模爬取或对平台造成运营干扰。
4. 应合理控制请求频率，避免给目标平台带来不必要的负担。
5. 不得用于任何非法或不当的用途。
