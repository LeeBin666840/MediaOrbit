# TikTok 采集说明

`social_media/tiktok/run.py` 同时支持顶部 `CONFIG` 配置与命令行参数。Cookie 及会话文件严禁写入命令行参数或提交到 Git 仓库。

## 快速使用（命令行 / IDE）

在 PyCharm 中打开 `social_media/tiktok/run.py`（使用本项目 `.venv`），填写顶部 `CONFIG["inputs"]` 后直接运行；或在项目根目录执行命令行：

```powershell
# 默认 api_cookie 模式：读取视频详情 + 最多 20 条一级评论（请替换为真实链接）
.venv/Scripts/python.exe social_media/tiktok/run.py "https://www.tiktok.com/@作者/video/视频ID"

# 仅读取视频资料与视频直链，不抓评论
.venv/Scripts/python.exe social_media/tiktok/run.py "https://www.tiktok.com/@作者/video/视频ID" --no-comments

# 调整评论数量上限为 50
.venv/Scripts/python.exe social_media/tiktok/run.py "https://www.tiktok.com/@作者/video/视频ID" --max-items 50
```

- 默认 `login_type="api_cookie"`，直接读取根目录 `.env` 中的 `TIKTOK_COOKIE_FILE` / `TIKTOK_COOKIE` 和 `TIKTOK_PROXY`，无需启动浏览器。
- `inputs` 填写完整的视频或作者主页 URL：`mode="detail"` 采集视频详情，`mode="creator"` 采集作者作品。
- `api_cookie` 详情模式保存 1 条作品，开启 `include_comments=True` 时额外抓取最多 `max_items` 条一级评论（任务计数为作品数加评论数）。
- 主页模式下 `max_items` 限制作品数，每部作品最多采集 `options.max_comments` 条评论。
- `api_cookie` 模式下 `include_sub_comments` 需保持 `False`；二级回复请使用 `api_session` 模式。

## Web 控制台使用

在项目根目录启动 `.venv/Scripts/python.exe -m core.app`，浏览器访问 `http://127.0.0.1:9000/tiktok`：

1. 选择「逆向 API + 本地 Cookie（推荐）」及对应采集模式，填写目标链接并按需勾选一级评论。
2. 页面支持配置分页大小、最大页数以及主页模式下每部作品的评论上限。
3. 任务结果可在「查看结果」及数据资产页浏览与导出。API 模式仅登记视频直链而不下载视频文件，ZIP 打包导出仅包含本地已下载文件。

日志与数据位置：

- 独立入口日志：`output/logs/standalone/tiktok/`
- Web 控制台任务日志：`output/logs/platform/tiktok/<任务ID>.log`
- 统一数据库：`output/state/crawler.db`

## 支持的采集路线

| `login_type` | 说明 |
| --- | --- |
| `api_cookie`（默认） | 无需浏览器。使用完整 TikTok Cookie 调用只读 API 后端，读取作品详情、视频直链与一级评论。Cookie 仅发送给 TikTok 域名（JSON 数组会自动过滤其它域名）。失效时直接报错，不自动切换浏览器。 |
| `api_session` | 高级只读 API 模式。无需浏览器、不自动下载媒体，基于导出的完整浏览器会话读取作者作品、视频详情、一级评论与二级回复。 |
| `browser_profile` | DrissionPage 持久化浏览器模式，复用专用浏览器登录态；作者模式支持下载视频，详情模式读取一级评论（不支持二级回复）。 |
| `configured_cookie` | DrissionPage 浏览器模式，运行时清理并导入配置的 Cookie（支持单行请求头、JSON 字典或浏览器 Cookie 数组）。 |

## 准备 TikTok API 只读后端

`api_cookie` 与 `api_session` 模式依赖固定版本的上游参考项目：

- 仓库地址：`https://github.com/cv-cat/TiktokApis`
- 锁定提交：`b3b2a448800e4ca9e061203b9ba1f53d1d6d3082`

参考仓库默认放置于 `output/reference-tiktokapis-20261023`（已被 `.gitignore` 忽略，不会随仓库推送）。首次使用时在项目根目录执行：

```powershell
git clone https://github.com/cv-cat/TiktokApis.git output/reference-tiktokapis-20261023
git -C output/reference-tiktokapis-20261023 checkout --detach b3b2a448800e4ca9e061203b9ba1f53d1d6d3082
.venv/Scripts/python.exe -m pip install -r social_media/tiktok/requirements-api.txt
```

- 第二条命令仅作用于上游参考仓库，切勿对 MediaOrbit 主仓库执行；已有参考目录时无需重复克隆。
- 也可在 `.env` 中通过 `TIKTOK_APIS_PATH` 指定已检出相同提交且未修改的本地目录；适配层会校验提交版本，拒绝加载未核验的版本。
- MediaOrbit 仓库不包含上游整包源码（该锁定提交未附带根目录 LICENSE，对外分发上游源码前请自行确认许可）。本仓库仅包含接口适配、分页调度、数据规范化与测试代码。

## 高级 `api_session` 会话导出（`api_cookie` 无需此步骤）

`api_session` 需要来自**同一正常浏览器页面**的 Cookie、页面可见 Cookie、UA、设备 ID 与存储状态，不可拼接不同会话或复用历史抓包签名。

当项目专用调试浏览器（默认端口 `9223`）已正常打开并显示 TikTok 作品或评论页时，可执行导出：

```powershell
.venv/Scripts/python.exe social_media/tiktok/export_api_session.py --port 9223
```

- 导出器仅连接已启动的本机调试浏览器，不新开浏览器、不读取日常浏览器资料、不自动登录、不绕过验证码。存在多个 TikTok 标签页时请只保留目标页或通过 `--tab-id` 指定，切勿将调试端口暴露到公网。
- 会话默认写入 `output/.browser_data/tiktok/api_runtime.json`（可通过 `.env` 中的 `TIKTOK_RUNTIME_FILE` 自定义）。该文件等同登录凭据，仅存本机，严禁分享或提交 Git。
- 页面空白、触发风控校验或未捕获有效接口请求时，导出器会拒绝生成文件。抓取二级回复还需要页面提供真实的 `root_referer` 视频根导航 URL。

### `api_session` 配置与命令行示例

```python
CONFIG = {
    "inputs": ["https://www.tiktok.com/@作者/video/视频ID"],
    "mode": "detail",
    "login_type": "api_session",
    "max_items": 100,
    "include_comments": True,
    "include_sub_comments": True,
    "options": {
        "page_size": 20,
        "max_pages": 20,
        "max_replies": 20,
        "max_comments": 20,
    },
}
```

- `detail + include_comments=True`：`max_items` 为该视频一级评论与回复的**总预算上限**，默认按每条一级评论紧跟其回复的顺序读取。
- `detail + include_comments=False`：仅读取视频详情与直链。
- `creator`：`max_items` 限制作品数；开启 `include_comments` 时每部作品额外读取最多 `max_comments` 条评论（含回复）。
- `max_replies`：单条一级评论的回复上限（同时受当前视频剩余总预算约束）。
- `page_size`：单页 1–35 条（接口实际返回可能少于设定值）。
- `max_pages`：每条分页链 1–100 页；达到上限但接口仍提示有更多数据时记录为部分完成/失败，不宣称全量结束。

命令行预览参数（不读取会话、不联网）：

```powershell
.venv/Scripts/python.exe social_media/tiktok/run.py "https://www.tiktok.com/@作者/video/视频ID" --login-type api_session --comments --sub-comments --max-items 100 --dry-run
```

## 数据规范与安全边界

- **游标与去重**：分页严格依赖接口返回的游标，按作品/评论 ID 去重；遇到循环游标、缺字段、业务错误、HTTP 错误、空响应或 HTTP 200 风控页均直接报错并终止，不自动重试或隐式切换模式。
- **层级关系**：二级回复记录 `parent_remote_id`，不会混作独立一级评论；每条数据先入库再输出日志。
- **中断保留**：中途失败会保留已入库记录，并明确报告 `partial` 状态与已保存计数。
- **媒体直链**：API 模式仅记录远程媒体地址而不下载视频（如需下载视频请使用 `browser_profile` 作者模式）；视频直链具有时效性，不保证长期有效。
- **只读与脱敏**：API 适配层仅访问指定的 TikTok HTTPS 页面及只读列表接口，禁止重定向至其它域名，不开放任何写操作；会话通过子进程标准输入传递，不进入命令行参数或日志。
