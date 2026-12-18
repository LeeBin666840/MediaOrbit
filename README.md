<div align="center">

<h1>🪐 MediaOrbit</h1>

<p><strong>找到内容，把它带回来。</strong><br/>
All-in-One Multi-Platform Social Media Collection, Direct Download &amp; Asset Studio</p>

<p>
  <img src="https://img.shields.io/badge/Python-3.13-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.13" />
  <img src="https://img.shields.io/badge/FastAPI-Web%20Studio-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/Platforms-13%20Connected-F59E0B?style=flat-square" alt="13 Platforms" />
  <img src="https://img.shields.io/badge/Direct%20Download-yt--dlp%20%2B%20FFmpeg-FF0000?style=flat-square" alt="yt-dlp + FFmpeg" />
  <img src="https://img.shields.io/badge/Mode-Web%20Portal%20%2B%20Pro%20Console%20%2B%20CLI-6366F1?style=flat-square" alt="Dual Mode" />
</p>

<p>
  <a href="#-界面预览">界面预览</a> •
  <a href="#-核心亮点">核心亮点</a> •
  <a href="#-13-平台能力矩阵">13 平台矩阵</a> •
  <a href="#-快速开始">快速开始</a> •
  <a href="#-项目结构">项目结构</a> •
  <a href="#-安全边界与特别声明">安全边界</a>
</p>

<br/>

<img src="assets/portal-home.png" alt="MediaOrbit 星空首页与直连下载门户" width="96%" />

</div>

---

## ✨ 界面预览

MediaOrbit 将轻量的**「首页直达」**与面向深度采集的**「专业后台」**融为一体，从单条视频秒下到多平台批量研究，一套界面无缝切换。

### 1. 🌌 星空首页 · 链接直达门户（`/`）
- **万能直连解析**：粘贴任意视频 / `m3u8` 链接点击 **「⚡ 解析直下」**，内置 `yt-dlp` + `FFmpeg` 自动嗅探最高画质并封装 MP4，支持 1,800+ 站点。
- **智能路由直达**：输入平台链接或关键词点击 **「识别并进入 ↗」**，自动识别平台与采集模式并跳转至对应工作台。
- **实时核心仪表盘**：直观展示 13 个已连接数据源、SSE 实时事件通道与本地资产计数。

### 2. 🎛 专业后台 · 统一采集中心（`/console`）
<p align="center">
  <img src="assets/pro-console.png" alt="MediaOrbit 专业后台统一采集中心" width="96%" />
</p>

- **13 平台独立工作区**：左侧深空毛玻璃导航直观区分国内 8 大平台与海外 5 大平台，实时呈现各平台账号健康状态点；表单内采用可折叠平台切换胶囊，释放首屏操作空间。
- **精细化采集编排**：按平台动态切换搜索 / 详情 / 创作者主页 / 直播 / 评论模式与登录方式（持久化浏览器 / Cookie / 逆向只读 API），主按钮与氛围光随所选平台联动。
- **并发调度与终端日志**：同平台串行防风控、跨平台并行提效，配合右侧任务看板、macOS 风格 SSE 实时终端日志及一键打包 ZIP 导出。
- **内建运维工具栏**：顶部集成全平台账号健康巡检、一键补登 / Cookie 导入、代理测速与后台会话保活，全站统一线性 SVG 图标体系。

### 3. 🗂 数据资产中心 · 画廊与结构化双视图（`/data`）
<p align="center">
  <img src="assets/data-assets.png" alt="MediaOrbit 统一数据资产管理中心" width="96%" />
</p>

- **SQLite + JSONL 双引擎归档**：作品、评论/事件、创作者与本地媒体附件统一沉淀至 `output/state/crawler.db`。
- **精修画廊卡片 & 表格双视图**：支持按数据类型、来源平台、任务 ID、关键词实时检索与 `CSV` / `JSON` 导出；无封面或源图不可达的视频自动切换为平台极光网格占位封面，底部以中文格式化矢量互动条展示赞/评/转/藏数据。

---

## ⚡ 核心亮点

| 维度 | 能力说明 |
| :--- | :--- |
| **双形态交互** | **首页直达**负责单条链接极速解析下载；**专业后台**负责多平台批量采集、评论挖掘、账号巡检与数据资产管理。 |
| **Web + CLI 双驱动** | 既可在 Web 工作台可视化调度，也可直接运行各平台独立 `social_media/<platform>/run.py`（支持 PyCharm 一键运行与命令行 `--dry-run`）。 |
| **多引擎自适应** | 按平台特性组合 `DrissionPage`、`Playwright`、纯 Python `a_bogus` / JS 签名 HTTP 客户端、可选 TikTok 只读 API 与 `yt-dlp`。 |
| **X / Twitter 专属能力** | 支持热榜趋势多地区（WOEID）快照监控（`/twitter/trends`）、互动评论采集与带显式人工确认保护的内容发布。 |
| **严格安全边界** | 凭据仅存 `.env` 或本机忽略目录，日志自动脱敏；发帖、点赞、评论、私信等账号写操作强制要求每次显式确认（`--confirm-write`）。 |

---

## 🌐 13 平台能力矩阵

<details open>
<summary><strong>🇨🇳 国内平台（8 个）</strong></summary>

| 平台 | 支持模式 | 评论采集 | 驱动引擎 | 独立 CLI 入口 |
| :--- | :--- | :---: | :--- | :--- |
| **小红书** | 搜索 / 笔记详情 / 创作者主页 | ✅ | DrissionPage | `social_media/xiaohongshu/run.py` |
| **抖音** | 搜索 / 用户 / 直播 / 创作者 / 详情 / 互动操作 | ✅ 二级 | DrissionPage + 纯 Python `a_bogus` | `social_media/douyin/run.py` |
| **微信视频号** | 创作者作品 / 搜索 / 详情 | ✅ | DrissionPage | `social_media/channels/run.py` |
| **哔哩哔哩** | 搜索 / 视频详情 / UP 主 / 热门 / 直播 | ✅ 二级 | Public API + Playwright | `social_media/bilibili/run.py` |
| **快手** | 搜索 / 作品详情 / 创作者主页 | ✅ 二级 | Playwright + GraphQL | `social_media/kuaishou/run.py` |
| **微博** | 搜索（支持时间与原创筛选）/ 详情 / 主页 | ✅ 二级 | Playwright / HTTP | `social_media/weibo/run.py` |
| **百度贴吧** | 搜索 / 帖子详情 / 用户主页 | ✅ 二级 | Playwright | `social_media/tieba/run.py` |
| **知乎** | 搜索 / 回答文章视频详情 / 创作者主页 | ✅ 二级 | Playwright + JS 签名 | `social_media/zhihu/run.py` |

</details>

<details open>
<summary><strong>🌍 海外平台（5 个）</strong></summary>

| 平台 | 支持模式 | 评论采集 | 驱动引擎 | 独立 CLI 入口 |
| :--- | :--- | :---: | :--- | :--- |
| **TikTok** | 创作者主页 / 视频详情（支持只读 API 路线） | ✅ 二级 | DrissionPage / Optional `TiktokApis` | `social_media/tiktok/run.py` |
| **X / Twitter** | 搜索 / 推文详情 / 用户主页 / 地区热榜 / 发布 | ✅ | Cookie HTTP + Playwright | `social_media/twitter/run.py` |
| **YouTube** | 频道作品 / 视频下载 | — | DrissionPage + `yt-dlp` | `social_media/youtube/run.py` |
| **Instagram** | 主页媒体下载 / 单条解析 | — | DrissionPage + HTTP | `social_media/instagram/dp_ins.py` |
| **Facebook** | Reels / 视频详情 / 创作者主页 | — | DrissionPage | `social_media/facebook/run.py` |

</details>

> 📘 更多独立入口参数、退出码与选项详情请查看 [social_media/README.md](social_media/README.md)；TikTok 只读 API 后端与会话导出说明请查看 [social_media/tiktok/README.md](social_media/tiktok/README.md)。

---

## 🚀 快速开始

### 1. 环境准备
- **Python 3.13**（推荐使用 [`uv`](https://docs.astral.sh/uv/) 创建虚拟环境）
- **Node.js**：用于部分平台 JS 签名计算及 `yt-dlp` 运行时解析
- **FFmpeg**：用于音视频合并与画质封装（加入系统 `PATH`，或在 `.env` 中配置 `FFMPEG_LOCATION`）
- **Chrome / Edge 或 Playwright 浏览器**：用于需要持久化浏览器会话的平台

### 2. 安装依赖与配置
```powershell
git clone https://github.com/LeeBin666840/MediaOrbit.git
cd MediaOrbit

# 创建 Python 3.13 虚拟环境并安装核心依赖
uv venv --python 3.13
uv pip install -r requirements.txt

# 可选：启用 TikTok 只读 API 路线（api_cookie / api_session）
uv pip install -r social_media/tiktok/requirements-api.txt

# 可选：运行 a_bogus/评论分析.py 时按需安装
# uv pip install jieba matplotlib wordcloud

# 初始化本机环境变量配置（.env 已被 Git 忽略，切勿提交）
Copy-Item .env.example .env
```

### 3. 启动 Web Studio
```powershell
.venv\Scripts\python.exe -m core.app
```
启动后即可访问：
- 🌌 **首页直达门户**：`http://127.0.0.1:9000/`
- 🎛 **专业后台控制台**：`http://127.0.0.1:9000/console`
- 🗂 **数据资产中心**：`http://127.0.0.1:9000/data`
- 📈 **X / Twitter 热榜观察台**：`http://127.0.0.1:9000/twitter/trends`

### 4. 独立 CLI 运行与离线验证
```powershell
# 查看指定平台支持的采集模式与附加选项
.venv\Scripts\python.exe social_media/twitter/run.py --list-modes

# 仅校验参数与目标（不启动浏览器、不落盘）
.venv\Scripts\python.exe social_media/twitter/run.py "AI" --dry-run

# 运行离线单元测试（无需网络或真实 Cookie）
.venv\Scripts\python.exe tools/test_offline.py
.venv\Scripts\python.exe -m unittest discover -s tests -p test_project_isolation.py -v
```

---

## 🧱 项目结构

```text
MediaOrbit/
├── assets/                # README 界面展示截图
├── core/                  # FastAPI Web Studio、任务调度、统一 SQLite 仓库、通用下载器与 X 趋势/发布
├── social_media/          # 13 个社媒平台适配器、采集引擎与独立 CLI 入口
├── common/                # 环境变量加载、路径规范、日志脱敏与公共工具
├── proxy_pool/            # 本地代理检测与可选 Redis / 拨号代理池
├── a_bogus/               # 抖音纯算 a_bogus 签名与评论分析工具脚本
├── tests/                 # 离线单元测试集
├── tools/                 # 离线测试启动器
├── setting.py             # 网络与代理兼容配置入口
├── .env.example           # 环境变量配置模板
└── requirements.txt       # 核心 Python 依赖清单
```

---

## 🔒 安全边界与特别声明

- **配置与数据隔离**：系统环境变量优先于根目录 `.env`；所有采集媒体、运行日志、浏览器登录资料及 SQLite 数据库（`output/state/crawler.db`）均写入 `output/`（已被 `.gitignore` 忽略），首次启动自动初始化。
- **可选 TikTok API 后端**：如需启用 TikTok `api_cookie` / `api_session` 模式，按 [social_media/tiktok/README.md](social_media/tiktok/README.md) 准备锁定版本的参考仓库至 `output/reference-tiktokapis-20261023`。
- **测试边界**：离线单测仅验证代码逻辑、CLI 入口与本地模拟交互，不代表目标平台接口、Cookie 或真实网络环境可用。

> **⚠️ 免责声明**
>
> 本项目仅供学习、技术研究与个人资料归档使用，严禁用于任何商业或违规用途：
> 1. 使用前请遵守目标平台的服务条款、`robots.txt` 协议及相关法律法规；
> 2. 请合理控制请求频率，避免对目标平台造成运营干扰或额外负担；
> 3. 因不当使用本项目产生的任何法律责任与后果均由使用者自行承担。
