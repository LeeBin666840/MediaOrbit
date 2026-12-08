"""Read X's actual Trending timeline; credentials never enter public snapshots."""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import shlex
import threading
import time
import uuid
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from common.env import load_project_env
from common.paths import BROWSER_DATA_ROOT, OUTPUT_ROOT
from .x_client import XReadClient, _COMMON_FEATURES, load_cookie_string, parse_cookies
from .trend_regions import PRIORITY_REGIONS, region_priority


SOURCE_URL = "https://x.com/explore/tabs/trending"
CONFIG_DIR = BROWSER_DATA_ROOT / "twitter" / "trends"
DEFAULT_TIMELINE = "VGltZWxpbmU6DAC2CwABAAAACHRyZW5kaW5nAAA="


class TrendsError(RuntimeError):
    def __init__(self, message, *, http_status=None, api_codes=(), stage=''):
        super().__init__(message)
        self.http_status = http_status
        self.api_codes = tuple(code for code in api_codes if type(code) is int)
        self.stage = stage


class TrendsBusy(TrendsError):
    pass


def parse_curl(text: str) -> tuple[dict, str]:
    """Parse, never execute, a captured GET command. Discard transient headers."""
    tokens = shlex.split(text.replace("\\\r\n", " ").replace("\\\n", " "))
    url, cookie, headers = "", "", {}
    for index, token in enumerate(tokens):
        if token in {"--request", "-X"}:
            if index + 1 >= len(tokens) or tokens[index + 1].upper() != "GET":
                raise ValueError("只接受热榜 GET 请求")
        if token.startswith(("--data", "--json")) or token == "-d":
            raise ValueError("热榜配置不接受请求正文或写操作")
        if token in {"--url", "--cookie", "-b", "--header", "-H"}:
            if index + 1 >= len(tokens):
                raise ValueError("cURL 参数不完整")
            value = tokens[index + 1]
            if token == "--url": url = value
            elif token in {"--cookie", "-b"}: cookie = value
            else:
                key, _, header_value = value.partition(":")
                headers[key.lower().strip()] = header_value.strip()
        elif token.startswith("https://x.com/") and not url:
            url = token
    parsed = urlsplit(url)
    match = re.fullmatch(r"/i/api/graphql/([\w-]+)/GenericTimelineById", parsed.path)
    if parsed.scheme != "https" or parsed.netloc != "x.com" or not match:
        raise ValueError("只接受 x.com 的 GenericTimelineById 热榜请求")
    params = parse_qs(parsed.query)
    variables = json.loads(params.get("variables", ["{}"]) [0])
    features = json.loads(params.get("features", ["{}"]) [0])
    if not isinstance(variables, dict):
        raise ValueError("variables 必须为对象")
    timeline = variables.get("timelineId", "")
    if not isinstance(timeline, str) or not timeline or len(timeline) > 4096:
        raise ValueError("请求缺少有效 timelineId")
    if not isinstance(features, dict) or any(type(value) is not bool for value in features.values()):
        raise ValueError("features 必须为布尔配置")
    cookie = cookie or headers.get("cookie", "")
    cookies = parse_cookies(cookie)
    if not cookies.get("auth_token") or not cookies.get("ct0"):
        raise ValueError("请求需要完整登录 Cookie：auth_token 和 ct0")
    # Never preserve cursor, CSRF header, Authorization or captured XCTID.
    profile = {"query_id": match.group(1), "timeline_id": timeline, "features": features,
               "language": headers.get("x-twitter-client-language", "en"),
               "user_agent": headers.get("user-agent", "")}
    return profile, cookie


def import_curl(path: Path, directory: Path = CONFIG_DIR) -> dict:
    profile, cookie = parse_curl(path.read_text(encoding="utf-8-sig"))
    directory.mkdir(parents=True, exist_ok=True)
    # Refuse to overwrite an existing private configuration unintentionally.
    if (directory / "request.json").exists() or (directory / "cookie.txt").exists():
        raise ValueError("本机已有热榜配置；请保留备份并移走旧配置后再导入")
    (directory / "request.json").write_text(json.dumps(profile, ensure_ascii=False, indent=2), encoding="utf-8")
    (directory / "cookie.txt").write_text(cookie, encoding="utf-8")
    return {"profile_path": str(directory / "request.json"), "cookie_path": str(directory / "cookie.txt"),
            "cursor_saved": False, "transient_headers_saved": False}


class XTrendsClient(XReadClient):
    def __init__(self, cookie_string="", proxy="", profile=None):
        super().__init__(cookie_string, proxy)
        self.profile = profile or {}

    @classmethod
    def from_environment(cls, explicit_cookie="", *, use_cookie=True):
        load_project_env()
        profile_path = CONFIG_DIR / "request.json"
        profile = json.loads(profile_path.read_text(encoding="utf-8")) if profile_path.is_file() else {}
        cookie_file = Path(os.getenv("X_TRENDS_COOKIE_FILE", "") or CONFIG_DIR / "cookie.txt")
        if explicit_cookie:
            cookie, source = explicit_cookie, "任务配置"
        elif cookie_file.is_file():
            cookie, source = cookie_file.read_text(encoding="utf-8-sig").strip(), str(cookie_file)
        else:
            cookie, source = load_cookie_string()
        if not use_cookie: cookie, source = "", ""
        proxy = os.getenv("X_PROXY", os.getenv("TWITTER_PROXY", "http://127.0.0.1:7890"))
        return cls(cookie, proxy, profile), source

    def _operation(self, name):
        if name == "GenericTimelineById" and name not in (self._registry.get("operations") or {}) and self.profile:
            query_id = self.profile.get("query_id", "")
            if not re.fullmatch(r"[\w-]+", query_id):
                raise TrendsError("本机热榜请求配置无效，请重新导入")
            return query_id, self.profile.get("features") or _COMMON_FEATURES
        return super()._operation(name)

    def _headers(self, method, path, referer):
        headers = super()._headers(method, path, referer)
        if self.profile.get("user_agent"): headers["user-agent"] = self.profile["user_agent"]
        headers["x-twitter-client-language"] = self.profile.get("language", "en")
        return headers

    def trends(self, cursor=""):
        if not self.logged_in:
            raise TrendsError("未配置 X 登录 Cookie，请设置 X_COOKIE_FILE 或导入本机热榜请求")
        variables = {"timelineId": self.profile.get("timeline_id", DEFAULT_TIMELINE),
                     "count": 40, "withQuickPromoteEligibilityTweetFields": True}
        if cursor: variables["cursor"] = cursor
        return self._request("GenericTimelineById", variables, referer=SOURCE_URL)

    def _rest_get(self, path, params=None):
        if not self.logged_in:
            raise TrendsError("未配置 X 登录 Cookie，请设置 X_COOKIE_FILE 或导入本机热榜请求")
        response = self.session.get("https://x.com" + path, params=params or {},
                                    headers=self._headers("GET", path, SOURCE_URL),
                                    cookies=self.cookies, proxies=self.proxies, timeout=30)
        if response.status_code != 200:
            raise TrendsError(f"X 地区热榜接口返回 HTTP {response.status_code}；没有回退到账号榜，请检查登录态或接口状态",
                              http_status=response.status_code, stage=path)
        try:
            result = response.json()
        except Exception as exc:
            raise TrendsError("X 地区热榜接口未返回 JSON；没有回退到账号榜", http_status=response.status_code, stage=path) from exc
        if isinstance(result, dict) and result.get("errors"):
            errors = result['errors']
            codes = [item.get('code') for item in errors if isinstance(item, dict)] if isinstance(errors, list) else []
            raise TrendsError("X 地区热榜接口返回错误；没有回退到账号榜",
                              http_status=response.status_code, api_codes=codes, stage=path)
        return result

    def available_regions(self):
        return parse_regions(self._rest_get("/i/api/1.1/trends/available.json"))

    def place_trends(self, woeid):
        # Explicit per-request location, not an account/settings write.
        return self._rest_get("/i/api/1.1/trends/place.json", {"id": woeid})


def parse_regions(payload):
    if not isinstance(payload, list): raise TrendsError("X 可用地区响应结构异常")
    regions = {}
    for item in payload:
        if not isinstance(item, dict): continue
        woeid = item.get("woeid")
        if type(woeid) is not int or woeid <= 0: continue
        code = str(item.get("countryCode") or "").upper()
        if woeid == 1:
            code = "WORLD"
        elif not re.fullmatch(r"[A-Z]{2}", code) or (item.get("placeType") or {}).get("name") != "Country":
            continue
        regions[code] = {"code": code, "name": str(item.get("name") or code), "woeid": woeid}
    if not regions: raise TrendsError("X 没有返回可用国家地区")
    return sorted(regions.values(), key=lambda item: (item["code"] != "WORLD", item["name"]))


def parse_place_trends(payload, region):
    if not isinstance(payload, list) or not payload or not isinstance(payload[0], dict):
        raise TrendsError("X 地区热榜响应结构异常；没有回退到账号榜")
    matching = [item for item in payload if isinstance(item, dict) and any(
        isinstance(loc, dict) and str(loc.get("woeid")) == str(region["woeid"])
        for loc in item.get("locations", []))]
    if len(matching) != 1:
        raise TrendsError("X 返回的位置与选择地区不一致，已拒绝展示；没有回退到账号榜")
    page = matching[0]
    trends, promoted = [], []
    for item in page.get("trends", []):
        if not isinstance(item, dict) or not item.get("name"): continue
        is_promoted = item.get("promoted_content") is not None and item.get("promoted_content") is not False
        count = item.get("tweet_volume")
        count = count if type(count) is int and count >= 0 else None
        row = {"rank": None if is_promoted else len(trends) + 1, "name": str(item["name"]),
               "category": "", "description": "", "post_count": count, "post_count_display": "",
               "search_url": _search_url(item.get("url"), str(item["name"])), "related": [], "promoted": is_promoted}
        (promoted if is_promoted else trends).append(row)
    return {"trends": trends, "promoted": promoted, "region_hints": [region["name"]],
            "cursor": "", "terminated": True, "has_errors": False,
            "upstream_as_of": page.get("as_of"), "upstream_created_at": page.get("created_at")}


def _walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values(): yield from _walk(value)
    elif isinstance(node, list):
        for value in node: yield from _walk(value)


def _search_url(value, name):
    parsed = urlsplit(value or "")
    query = parse_qs(parsed.query).get("query", parse_qs(parsed.query).get("q", [name]))[0]
    # Never expose arbitrary upstream URLs or deep-link schemes in the UI.
    return "https://x.com/search?q=" + quote(query, safe="") + "&src=trend_click"


def parse_trends(payload):
    if not isinstance(payload, dict): raise TrendsError("热榜响应不是 JSON 对象")
    organic, promoted, regions = [], [], []
    cursor, terminated = "", False
    for node in _walk(payload):
        if node.get("type") == "TimelineTerminateTimeline" and str(node.get("direction", "")).lower() == "bottom":
            terminated = True
        if str(node.get("cursorType", "")).lower() == "bottom": cursor = str(node.get("value") or "")
        if node.get("itemType") != "TimelineTrend": continue
        name = str(node.get("name") or "").strip()
        if not name: continue
        metadata = node.get("trend_metadata") or node.get("trendMetadata") or {}
        rank = str(node.get("rank") or "")
        rank = int(rank) if rank.isdigit() and int(rank) > 0 else None
        context = str(metadata.get("domain_context") or metadata.get("domainContext") or "")
        region_match = re.search(r"^Trending in (.+)$", context, re.I)
        if region_match and region_match.group(1) not in regions: regions.append(region_match.group(1))
        count = metadata.get("tweet_count", metadata.get("post_count", node.get("tweet_count")))
        count = count if type(count) is int and count >= 0 else None
        row = {"rank": rank, "name": name, "category": context, "description": str(node.get("description") or ""),
               "post_count": count,
               "post_count_display": str(metadata.get("meta_description") or metadata.get("metaDescription") or ""),
               "search_url": _search_url((node.get("trend_url") or {}).get("url"), name),
               "related": [str(value["name"]) for value in node.get("grouped_trends", []) if isinstance(value, dict) and value.get("name")],
               "promoted": bool(node.get("promoted_metadata") or node.get("promotedMetadata"))}
        (promoted if row["promoted"] else organic).append(row)
    return {"trends": organic, "promoted": promoted, "cursor": cursor, "terminated": terminated,
            "region_hints": regions, "has_errors": bool(payload.get("errors"))}


class TrendsService:
    def __init__(self, directory=None, client_factory=None):
        self.directory = directory or OUTPUT_ROOT / "state" / "twitter_trends"
        self.client_factory = client_factory or (lambda: XTrendsClient.from_environment()[0])
        self._lock = threading.Lock()
        self._last_request = 0.0
        self._region_requests = {}
        self._regions = []
        self._regions_at = 0.0
        self._regions_lock = threading.Lock()

    def latest(self, country_code=None):
        paths = sorted(self.directory.glob("*.json"), reverse=True) if self.directory.exists() else []
        for path in paths:
            snapshot = json.loads(path.read_text(encoding="utf-8"))
            if country_code is None or snapshot.get("country_code", "") == country_code:
                return snapshot
        return None

    def regions(self, client=None):
        with self._regions_lock:
            if self._regions and time.monotonic() - self._regions_at < 3600:
                return list(self._regions)
            own_client = client is None
            client = client or self.client_factory()
            try:
                self._regions = client.available_regions()
                self._regions_at = time.monotonic()
                return list(self._regions)
            finally:
                if own_client: client.close()

    def get(self, snapshot_id):
        if not re.fullmatch(r"\d{8}T\d{6}\d{6}Z_[0-9a-f]{8}", snapshot_id):
            raise ValueError("无效快照 ID")
        return json.loads((self.directory / (snapshot_id + ".json")).read_text(encoding="utf-8"))

    def refresh(self, region_note="", max_pages=3, country_code=""):
        country_code = country_code.strip().upper()
        if country_code and not re.fullmatch(r"[A-Z]{2}|WORLD", country_code):
            raise TrendsError("地区必须为两位国家代码（例如 JP），或 WORLD")
        if not self._lock.acquire(blocking=False): raise TrendsBusy("正在读取热榜，请等待本次刷新完成")
        client = None
        try:
            now = time.monotonic()
            previous = self._region_requests.get(country_code, 0) if country_code else self._last_request
            if previous and now - previous < 15:
                raise TrendsBusy("同一地区刷新过于频繁，请等待 15 秒后再试")
            if country_code: self._region_requests[country_code] = now
            else: self._last_request = now
            client = self.client_factory()
            region = None
            if country_code:
                region = next((item for item in self.regions(client) if item["code"] == country_code), None)
                if not region:
                    label = dict(PRIORITY_REGIONS).get(country_code, country_code)
                    raise TrendsError(f"{country_code} {label}：X 当前没有提供该地区热榜；不会用其他地区或账号榜替代")
            trends, promoted, regions, seen, raw_pages = [], [], [], set(), []
            cursor, complete, warning = "", False, ""
            for page in range(max_pages):
                try:
                    payload = client.place_trends(region["woeid"]) if region else client.trends(cursor)
                    parsed = parse_place_trends(payload, region) if region else parse_trends(payload)
                except Exception:
                    if not trends: raise
                    warning = "后续页读取失败；以下为已读取的部分结果，不是完整榜单"
                    break
                raw_pages.append(payload)
                for group in ("trends", "promoted"):
                    target = trends if group == "trends" else promoted
                    for row in parsed[group]:
                        key = (group, row["rank"], row["name"])
                        if key not in seen: target.append(row); seen.add(key)
                regions.extend(value for value in parsed["region_hints"] if value not in regions)
                if parsed["has_errors"]:
                    warning = "上游返回部分错误，榜单可能不完整"
                    break
                next_cursor = parsed["cursor"]
                if parsed["terminated"] or not next_cursor:
                    complete = True
                    break
                if next_cursor == cursor:
                    warning = "接口重复返回同一游标，已停止；榜单可能不完整"
                    break
                cursor = next_cursor
                if page + 1 < max_pages: time.sleep(.8)
            if not trends: raise TrendsError("响应没有自然热榜条目，可能是登录态失效或页面结构已变化；未覆盖旧快照")
            if not complete and not warning: warning = "已达到分页上限，仅显示已返回的榜单条目"
            timestamp = datetime.now(timezone.utc)
            snapshot_id = timestamp.strftime("%Y%m%dT%H%M%S%fZ_") + uuid.uuid4().hex[:8]
            snapshot = {"id": snapshot_id, "source_url": SOURCE_URL,
                        "operation": "trends/place" if region else "GenericTimelineById",
                        "captured_at": timestamp.isoformat(), "captured_at_cn": timestamp.astimezone(timezone(timedelta(hours=8))).isoformat(),
                        "region_note": region_note.strip(), "country_code": country_code,
                        "region_name": region["name"] if region else "账号当前榜",
                        "region_woeid": region["woeid"] if region else None,
                        "region_priority": region_priority(country_code),
                        "region_verified": bool(region), "region_hints": regions,
                        "region_explanation": "按请求 WOEID 查询，响应 locations 已核对；不修改账号设置" if region else "由账号探索设置决定，未独立核实地区",
                        "rank_source": "response_order" if region else "upstream_rank",
                        "upstream_as_of": parsed.get("upstream_as_of"),
                        "complete": complete, "warning": warning, "page_count": len(raw_pages),
                        "trends": trends, "promoted": promoted}
            self.directory.mkdir(parents=True, exist_ok=True)
            path = self.directory / (snapshot_id + ".json")
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps({**snapshot, "raw_pages": raw_pages}, ensure_ascii=False, indent=2), encoding="utf-8")
            temp.replace(path)
            return snapshot
        finally:
            try:
                if client is not None: client.close()
            finally:
                self._lock.release()


def public_snapshot(snapshot):
    return {key: value for key, value in snapshot.items() if key != "raw_pages"} if snapshot else None


def snapshot_csv(snapshot):
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(["排名", "话题", "分类", "帖子数量", "数量原文", "关联话题", "搜索链接", "推广", "地区备注（未核实）", "采集时间", "国家代码", "地区", "WOEID", "地区已核对", "排名来源", "上游榜单时间", "业务地区优先级"])
    for row in snapshot["trends"] + snapshot["promoted"]:
        cells = [row["rank"], row["name"], row["category"], row["post_count"], row["post_count_display"],
                 " / ".join(row["related"]), row["search_url"], row["promoted"], snapshot["region_note"], snapshot["captured_at_cn"],
                 snapshot.get("country_code", ""), snapshot.get("region_name", "账号当前榜"), snapshot.get("region_woeid"),
                 snapshot["region_verified"], snapshot.get("rank_source", "upstream_rank"), snapshot.get("upstream_as_of"), snapshot.get("region_priority")]
        # Public trend names can still contain spreadsheet formula payloads.
        writer.writerow(["'" + value if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")) else value for value in cells])
    return "\ufeff" + buffer.getvalue()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="导入本机 X 热榜 cURL 配置（不执行请求）")
    parser.add_argument("--import-curl", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(import_curl(args.import_curl), ensure_ascii=False))
