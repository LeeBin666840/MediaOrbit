"""Local platform runners: reuse adapters without importing the web application."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
from copy import deepcopy
from datetime import date, datetime
import importlib
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid

from common.input_normalizer import normalize_platform_input, public_xhs_url
from common.paths import OUTPUT_ROOT
from core.base import CrawlerContext
from social_media.runtime_logging import task_logging, detailed_records


PLATFORMS = {
    "xiaohongshu": "xhs", "instagram": "ins", "tiktok": "tiktok",
    "douyin": "douyin", "youtube": "youtube", "facebook": "facebook",
    "twitter": "twitter", "bilibili": "bilibili", "kuaishou": "kuaishou",
    "weibo": "weibo", "tieba": "tieba", "zhihu": "zhihu",
    "channels": "channels",
}
WRITE_MODES = {"like", "favorite", "comment", "direct_message", "live_chat"}
BOOL_OPTIONS = {"headless", "cdp", "use_proxy", "download_images", "download_videos",
                "include_retweet_media", "only_original"}
OPTIONS = {
    "bilibili": {"max_comments", "download_images"},
    "twitter": {"max_comments"},
    "tiktok": {"max_comments", "max_replies", "page_size", "max_pages"},
    "kuaishou": {"headless", "cdp", "use_proxy", "max_comments", "download_images"},
    "tieba": {"headless", "cdp", "use_proxy", "max_comments", "download_images"},
    "zhihu": {"headless", "cdp", "use_proxy", "max_comments", "download_images"},
    "weibo": {"headless", "cdp", "use_proxy", "max_comments", "search_type", "start_date",
              "end_date", "only_original", "download_images", "download_videos", "include_retweet_media"},
    "douyin": {"live_seconds", "cookie_file", "action_text"},
}


def load_crawler(folder: str):
    """Import only the selected adapter, never core.sources or core.app."""
    if folder not in PLATFORMS:
        raise ValueError("未知平台目录")
    importlib.import_module(f"social_media.{folder}.adapter")
    from core.registry import get_crawler
    return get_crawler(PLATFORMS[folder])


def build_parser(folder: str, crawler, defaults: dict) -> argparse.ArgumentParser:
    cap = crawler.capabilities
    parser = argparse.ArgumentParser(
        description=f"{crawler.display_name} 独立执行，不启动网页。" + cap.input_placeholder,
        epilog="无输入时只显示帮助；Cookie 等凭据填写根目录 .env，不放在参数或代码中。",
    )
    parser.add_argument("inputs", nargs="*", help="关键词、ID 或链接；多个用空格分隔")
    parser.add_argument("--input-file", type=Path, help="UTF-8 输入清单，每行一个；相对当前工作目录")
    parser.add_argument("--mode", choices=cap.modes, default=defaults.get("mode") or cap.default_mode)
    parser.add_argument("--login-type", choices=cap.login_methods,
                        default=defaults.get("login_type") or cap.default_login_method)
    parser.add_argument("--max-items", type=int, default=defaults.get("max_items", 20), help="每个输入的数量目标，1–1000；单位以平台为准")
    parser.add_argument("--comments", action=argparse.BooleanOptionalAction, default=defaults.get("include_comments", False))
    parser.add_argument("--sub-comments", action=argparse.BooleanOptionalAction, default=defaults.get("include_sub_comments", False))
    parser.add_argument("--options", type=json.loads, default=deepcopy(defaults.get("options", {})),
                        help="平台附加选项 JSON；整体覆盖代码配置，不接受 Cookie/Token")
    parser.add_argument("--dry-run", action="store_true", help="只校验并预览，不启动浏览器、不采集、不落盘")
    parser.add_argument("--list-modes", action="store_true", help="显示本平台模式、登录方式和可用附加选项")
    parser.add_argument("--confirm-write", action="store_true", help="本次显式确认单目标账号写操作；代码配置不能代替此参数")
    return parser


def validate_options(platform: str, options: dict) -> dict:
    if not isinstance(options, dict):
        raise ValueError("options 必须是 JSON 对象")
    allowed = OPTIONS.get(platform, set())
    if any(not isinstance(key, str) or key not in allowed for key in options):
        raise ValueError("options 含未知或敏感字段，请通过 --list-modes 查看支持项；凭据放根目录 .env")
    result = deepcopy(options)
    if platform == 'tiktok':
        from social_media.tiktok.read_collector import read_options
        read_options(result)
    for key, value in result.items():
        if key in BOOL_OPTIONS and not isinstance(value, bool):
            raise ValueError(f"{key} 必须为布尔值")
        if key == "max_comments" and (type(value) is not int or not 1 <= value <= 1000):
            raise ValueError("max_comments 必须是 1–1000 的整数")
        if key == "live_seconds" and (type(value) is not int or not 5 <= value <= 3600):
            raise ValueError("live_seconds 必须是 5–3600 的整数")
        if key in {"cookie_file", "action_text", "start_date", "end_date", "search_type"} and not isinstance(value, str):
            raise ValueError(f"{key} 必须是字符串")
    if platform == "weibo":
        if result.get("search_type", "default") not in {"default", "real_time", "popular", "video"}:
            raise ValueError("search_type 仅支持 default/real_time/popular/video")
        dates = {}
        for key in ("start_date", "end_date"):
            value = result.get(key, "").strip()
            if value:
                try:
                    dates[key] = date.fromisoformat(value)
                except ValueError:
                    raise ValueError(f"{key} 必须为 YYYY-MM-DD") from None
        if dates.get("start_date") and dates.get("end_date") and dates["start_date"] > dates["end_date"]:
            raise ValueError("开始日期不能晚于结束日期")
    if result.get("cookie_file"):
        result["cookie_file"] = str(Path(result["cookie_file"]).expanduser().resolve())
    return result


def prepare(crawler, args, inputs: list[str]) -> tuple[list[dict], dict]:
    cap, platform = crawler.capabilities, crawler.platform
    if args.mode not in cap.modes or args.login_type not in cap.login_methods:
        raise ValueError("代码配置中的 mode 或 login_type 不受当前平台支持")
    if type(args.max_items) is not int or not 1 <= args.max_items <= 1000:
        raise ValueError("max_items 必须是 1–1000 的整数")
    if type(args.comments) is not bool or type(args.sub_comments) is not bool:
        raise ValueError("评论开关必须是布尔值")
    if args.comments and not cap.supports_comments:
        raise ValueError("当前平台不支持评论采集")
    if args.sub_comments and (not args.comments or not cap.supports_sub_comments):
        raise ValueError("二级评论需要先启用一级评论，且平台支持二级评论")
    options = validate_options(platform, args.options)
    tiktok_api = platform == 'tiktok' and args.login_type in {'api_cookie', 'api_session'}
    if platform == 'tiktok' and args.sub_comments and args.login_type != 'api_session':
        raise ValueError('TikTok 二级回复需要 api_session 登录方式')
    writing = platform == "douyin" and args.mode in WRITE_MODES
    if writing:
        if len(inputs) != 1 or args.comments or args.sub_comments or args.login_type != "browser_profile":
            raise ValueError("账号操作仅允许一个目标、浏览器登录态，不能同时采集评论")
        from social_media.douyin.actions import validate_action_request
        validate_action_request(args.mode, inputs[0], options.get("action_text", ""), confirmed=args.confirm_write)
        options["confirm_write"] = True
    elif args.confirm_write or "action_text" in options:
        raise ValueError("非账号操作模式不接受写操作确认或发送正文")
    planned = []
    for value in inputs:
        mode = args.mode
        if not writing:
            mode, _, _ = normalize_platform_input(platform, mode, value)
        if mode not in cap.modes:
            raise ValueError("输入推断出的模式不受当前平台支持")
        if args.comments and platform in {"douyin", "tiktok", "xhs"} and mode != "detail" and not tiktok_api:
            raise ValueError("当前平台的评论只支持 detail 模式，请提供单条内容链接")
        if platform in {"douyin", "tiktok"} and mode == "detail":
            if not args.comments and not tiktok_api:
                raise ValueError("抖音/TikTok detail 用于评论采集，请开启 --comments")
            if platform == "douyin":
                from social_media.douyin.comments import extract_aweme_id
                extract_aweme_id(value)
            else:
                from social_media.tiktok.web_data import extract_video_id
                extract_video_id(value)
        if tiktok_api:
            from social_media.tiktok.readonly_api import tiktok_url
            tiktok_url(value, video=mode == 'detail')
        public = public_xhs_url(value) if platform == "xhs" else value
        item_options = deepcopy(options)
        if public != value:
            item_options["_xhs_private_urls"] = {public: value}
        # Preserve full URLs: download adapters derive destination folders from them.
        planned.append({"input": public, "mode": mode, "options": item_options})
    return planned, options


def redactor(extra: list[str] = ()):
    secrets = [value for key, value in os.environ.items()
               if re.search(r"COOKIE|TOKEN|SECRET|PASSWORD|API_KEY|ACCESS_KEY", key, re.I)
               and not key.endswith(("_FILE", "_PATH")) and len(value) >= 4]
    secrets.extend(value for value in extra if value)
    def clean(value):
        text = str(value)
        for secret in sorted(set(secrets), key=len, reverse=True):
            text = text.replace(secret, "[REDACTED]")
        return re.sub(r'''(?i)((?:xsec_token|access_token|auth_token|ct0|csrf_token|token)["']?\s*[:=]\s*["']?)[^&#\s;"']+''', r"\1[REDACTED]", text)
    return clean


@contextmanager
def platform_lock(platform: str):
    """OS lock is released on exit/crash; coordinates independent CLI processes."""
    folder = OUTPUT_ROOT / "state" / "standalone-locks"
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / f"{platform}.lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise RuntimeError("该平台已有独立任务运行，请等待结束后再启动") from None
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def execute(crawler, args, planned: list[dict], clean) -> int:
    from core.indexing import get_browser
    from core.sinks import FolderSink

    task_id = "cli_" + uuid.uuid4().hex[:12]
    folder = OUTPUT_ROOT / "logs" / "standalone" / crawler.platform
    with platform_lock(crawler.platform):
        folder.mkdir(parents=True, exist_ok=True)
        prefix = datetime.now().strftime("%Y%m%d-%H%M%S") + "_" + task_id
        report_file, log_file = folder / (prefix + ".json"), folder / (prefix + ".log")
        report = {"task_id": task_id, "platform": crawler.platform, "status": "running",
                  "start_ts": time.time(), "items": []}
        code = 1
        with task_logging(log_file, clean) as emit, detailed_records(task_id, emit, clean) as details:
            emit("INFO", f"开始独立任务 {task_id}；日志：{log_file}")
            emit("WARNING", "请勿同时运行网页控制台的同平台任务。API 模式不启动浏览器；浏览器模式沿用原登录资料，结束后不强制关闭浏览器。")
            try:
                for item in planned:
                    row = {"input": clean(item["input"]), "mode": item["mode"], "count": 0, "status": "running"}
                    report["items"].append(row)
                    try:
                        browser_key = {"xhs": "xhs_cookie", "tiktok": "tiktok_cookie"}.get(crawler.platform, crawler.platform) if args.login_type == "configured_cookie" else crawler.platform
                        api_session = crawler.platform == 'tiktok' and args.login_type in {'api_cookie', 'api_session'}
                        dp = get_browser(browser_key) if not api_session and crawler.requires_browser(mode=item["mode"], include_comments=args.comments) else None
                        safe_name = re.sub(r'[\\/*?:"<>|\x00-\x1f]', "_", item["input"])[:30].strip(" .") or "item"
                        if safe_name.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
                            safe_name = "_" + safe_name
                        output = OUTPUT_ROOT / crawler.platform / safe_name
                        ctx = CrawlerContext(
                            keyword=item["input"], output_dir=str(output),
                            sink=FolderSink(crawler.platform, str(output), str(OUTPUT_ROOT / crawler.platform / "_index.jsonl"), f"{crawler.platform}/{safe_name}"),
                            emit_log=emit, max_items=args.max_items, task_id=task_id, dp=dp,
                            mode=item["mode"], login_type=args.login_type,
                            include_comments=args.comments, include_sub_comments=args.sub_comments,
                            options=deepcopy(item["options"]),
                        )
                        emit("INFO", f"执行 {row['mode']}：{row['input']}")
                        count = crawler.run(ctx) or 0
                        if type(count) is not int or count < 0:
                            raise ValueError("平台返回了无效的结果计数")
                        row.update(count=count, status="completed" if count else "empty")
                        emit("INFO", f"本项结束，结果计数 {count}（平台单位，非统一媒体数量）")
                    except Exception as error:
                        row.update(status="failed", error=clean(f"{type(error).__name__}: {error}"))
                        if crawler.platform == 'tiktok':
                            from social_media.tiktok.read_collector import TikTokPartialError
                            if isinstance(error, TikTokPartialError):
                                row.update(status='partial', count=error.saved_count)
                        emit("ERROR", row["error"])
                statuses = [row["status"] for row in report["items"]]
                if all(status == "completed" for status in statuses):
                    report["status"], code = "completed", 0
                elif "completed" in statuses or "partial" in statuses:
                    report["status"], code = "partial", 1
                else:
                    report["status"] = "failed" if "failed" in statuses else "empty"
            except KeyboardInterrupt:
                report["status"], code = "cancelled", 130
                if report["items"] and report["items"][-1]["status"] == "running":
                    report["items"][-1]["status"] = "cancelled"
                emit("WARNING", "任务已取消，已采集的数据保留；未执行的输入不会继续运行。")
            finally:
                report["end_ts"] = time.time()
                report["logged_records"] = dict(details.counts)
                report_file.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
                emit("INFO", f"已输出的详细记录（去重后）：{dict(details.counts)}")
                emit("INFO", f"任务状态：{report['status']}；摘要：{report_file}")
        return code


def main(folder: str, defaults: dict | None = None, argv: list[str] | None = None) -> int:
    defaults = defaults or {}
    clean = redactor()
    try:
        crawler = load_crawler(folder)
        parser = build_parser(folder, crawler, defaults)
        args = parser.parse_args(argv)
        if args.list_modes:
            print(json.dumps({"platform": crawler.platform, **crawler.capabilities.to_dict(),
                              "options": sorted(OPTIONS.get(crawler.platform, set()))}, ensure_ascii=False, indent=2))
            return 0
        inputs = list(args.inputs)
        if args.input_file is not None:
            inputs.extend(args.input_file.read_text(encoding="utf-8-sig").splitlines())
        elif not inputs:
            inputs = defaults.get("inputs", [])
        if not isinstance(inputs, (list, tuple)) or any(not isinstance(value, str) for value in inputs):
            raise ValueError("inputs 必须是字符串列表")
        inputs = list(dict.fromkeys(value.strip() for value in inputs if value.strip()))
        if not inputs:
            parser.print_help()
            print("\n尚未设置输入：填写 run.py 顶部 CONFIG['inputs']，或从命令行传入。未执行采集。")
            return 0
        planned, options = prepare(crawler, args, inputs)
        clean = redactor([options.get("action_text", "")])
        if args.dry_run:
            preview = {"platform": crawler.platform, "login_type": args.login_type, "max_items": args.max_items,
                       "comments": args.comments, "sub_comments": args.sub_comments,
                       "items": [{"input": clean(item["input"]), "mode": item["mode"]} for item in planned],
                       "output_root": str(OUTPUT_ROOT), "executed": False}
            print(json.dumps(preview, ensure_ascii=False, indent=2))
            return 0
        return execute(crawler, args, planned, clean)
    except (ValueError, OSError, ImportError, RuntimeError) as error:
        print(clean(f"无法运行：{type(error).__name__}: {error}"), file=sys.stderr)
        return 2
