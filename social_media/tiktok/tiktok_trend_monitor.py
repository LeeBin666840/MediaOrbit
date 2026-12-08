import argparse
import csv
import json
import locale
import os
import re
from datetime import datetime

from prettytable import PrettyTable
import requests
from common.env import env, load_project_env, parse_cookie_header
from social_media.tiktok.trend_protocol import hashtag_page


load_project_env()
# 1. 代理配置（根据你的本地客户端端口调整）
_proxy = env("TIKTOK_PROXY", "http://127.0.0.1:7890")
PROXIES = {
    "http": _proxy,
    "https": _proxy,
}

# 2. 完整真实 Headers
HEADERS = {
    "accept": "application/json, text/plain, */*",
    "accept-language": "zh-CN,zh;q=0.9",
    "agw-js-conv": "str",
    "cache-control": "no-cache",
    "content-type": "application/json",
    "origin": "https://ads.tiktok.com",
    "pragma": "no-cache",
    "priority": "u=1, i",
    "referer": (
        "https://ads.tiktok.com/creative/creativeCenter/trends/hashtag?locale=en&deviceType=pc&region=US&period=7"
    ),
    "sec-ch-ua": (
        '"Not=A?Brand";v="99", "Google Chrome";v="151", "Chromium";v="151"'
    ),
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "sec-fetch-dest": "empty",
    "sec-fetch-mode": "cors",
    "sec-fetch-site": "same-origin",
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML,"
        " like Gecko) Chrome/151.0.0.0 Safari/537.36"
    ),
    "x-csrftoken": "",
}

# 3. Cookies 从环境变量或本机 JSON 文件加载，禁止写入仓库
def load_cookies() -> dict[str, str]:
    raw = os.getenv("TIKTOK_COOKIE_JSON", "").strip()
    header_cookie = os.getenv("TIKTOK_COOKIE", "").strip()
    cookie_file = os.getenv("TIKTOK_COOKIE_FILE", "").strip()
    if cookie_file:
        with open(cookie_file, "r", encoding="utf-8") as file:
            raw = file.read().strip()
    if not raw and header_cookie:
        return parse_cookie_header(header_cookie)
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        parsed = parse_cookie_header(raw)
        if not parsed:
            raise RuntimeError("TIKTOK Cookie 必须是 JSON 对象或 Cookie 请求头字符串") from exc
    if not isinstance(parsed, dict):
        raise RuntimeError("TIKTOK Cookie JSON 顶层必须是对象")
    return {str(key): str(value) for key, value in parsed.items()}


COOKIES = load_cookies()
HEADERS["x-csrftoken"] = (
    os.getenv("TIKTOK_CSRF_TOKEN", "").strip()
    or COOKIES.get("csrftoken", "")
    or COOKIES.get("passport_csrf_token", "")
)


class TikTokTrendListener:

    def __init__(self):
        self.url = (
            "https://ads.tiktok.com/CreativeOne/KnowledgeAPI/GetHashtagList"
        )

    def _fetch_page(
        self, country_code="US", time_range=7, page=1, limit=20
    ) -> tuple[list[dict], bool]:
        """抓取一页数据，返回（热点列表，是否还有下一页）。"""
        country_code = country_code.upper()
        payload = {
            "timeRange": time_range,
            "countryCode": country_code,
            "page": page,
            "limit": limit,
        }

        try:
            headers = {
                **HEADERS,
                "referer": (
                    "https://ads.tiktok.com/creative/creativeCenter/trends/hashtag"
                    f"?locale=en&deviceType=pc&region={country_code}&period={time_range}"
                ),
            }
            resp = requests.post(
                self.url,
                headers=headers,
                cookies=COOKIES,
                json=payload,
                proxies=PROXIES,
                timeout=15,
            )

            if resp.status_code != 200:
                print(f"[!] HTTP 请求失败，状态码: {resp.status_code}")
                return [], False

            res_json = resp.json()

            # 当前接口使用 BaseResp/items；保留旧版 code/data/list 的兼容处理。
            raw_list, has_more = hashtag_page(res_json)

            trends = []
            for item in raw_list:
                trends.append({
                    "rank": item.get("rankIndex", item.get("rank")),
                    "hashtag": item.get("hashtagName", item.get("hashtag_name")),
                    "hashtag_id": item.get("hashtagID", item.get("hashtag_id")),
                    "video_count": item.get("publishCnt", item.get("video_count", 0)),
                    "view_count": item.get("vv", item.get("view_count", 0)),
                    "rank_diff": item.get("rankDiff", item.get("rank_diff", 0)),
                    "is_new": item.get("isNewToTop100", item.get("is_new_to_top_100", False)),
                    "industry_ids": json.dumps(item.get("industryIDs", []), ensure_ascii=False),
                    "popularity_curve": json.dumps(item.get("popularityCurve", []), ensure_ascii=False),
                    "top_creators": json.dumps(item.get("topCreators", []), ensure_ascii=False),
                    "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
                })
            return trends, has_more

        except (requests.exceptions.RequestException, ValueError) as e:
            print(f"[!] 网络或代理连接异常: {e}")
            return [], False

    def fetch_all(self, country_code="US", time_range=7, limit=20) -> list[dict]:
        """自动翻页，直到接口明确没有更多数据。"""
        all_trends = []
        page = 1
        while True:
            trends, has_more = self._fetch_page(country_code, time_range, page, limit)
            all_trends.extend(trends)
            if not trends or not has_more:
                return all_trends
            page += 1

    def fetch(
        self, country_code="US", time_range=7, page=1, limit=20
    ) -> list[dict]:
        """兼容旧调用方式：仅抓取指定页。需要全榜请使用 fetch_all。"""
        trends, _ = self._fetch_page(country_code, time_range, page, limit)
        return trends

    def save_csv(self, data: list[dict], country="US"):
        if not data:
            return
        os.makedirs("data", exist_ok=True)
        filename = f"data/tiktok_trends_{country}_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"
        with open(filename, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=data[0].keys())
            writer.writeheader()
            writer.writerows(data)
        print(f"[✓] 数据已自动归档至: {os.path.abspath(filename)}")

    def render_output(self, data: list[dict]):
        if not data:
            return

        top_tags = [f"#{item['hashtag']}" for item in data[:4]]
        tags_str = " ".join(top_tags)

        print("\n" + "=" * 70)
        print("🤖 [AI 视频生成 Prompt 建议 - 可直接贴给 LLM]")
        print("=" * 70)
        print(f"""
Role: TikTok Viral Video Creator.
Today's Trending Hashtag Focus: #{data[0]['hashtag']}

Generate a 30-second script optimized for high completion rate and comment debate:
1. Hook (0-2s): A high-friction question or shocking premise based on #{data[0]['hashtag']}.
2. Core Content (3-25s): 3 rapid-fire twists / 'Would You Rather' options / What-If scenarios.
3. Call-to-Action (25-30s): Force viewers to pick a side in the comment section.

Suggested Hashtags: {tags_str} #fyp #viral
        """)

        print("=" * 70)
        print("📝 [Challenge 汇报执行 Log]")
        print("=" * 70)
        print(f"""
### {datetime.now().strftime('%Y-%m-%d')} 执行 Log
- **监听维度**：TikTok 美国区 7 天飙升榜（已接入真实鉴权接口）
- **头部热点**：#{data[0]['hashtag']}（关联视频量: {data[0]['video_count']}，播放量: {data[0]['view_count']}）
- **产出动作**：基于热词语义由 AI 自动装配分镜脚本，生成视频并注入标签矩阵：{tags_str}。
        """)
        print("=" * 70)


def detect_country_code() -> str:
    """从环境变量或系统区域设置取得 ISO 两位国家代码，无法识别时使用 US。"""
    configured = os.getenv("TIKTOK_TREND_COUNTRY", "").strip().upper()
    if re.fullmatch(r"[A-Z]{2}", configured):
        return configured

    locale_names = (locale.getdefaultlocale()[0], locale.getlocale()[0])
    for system_locale in locale_names:
        match = re.search(r"[_-]([A-Za-z]{2})$", system_locale or "")
        if match:
            return match.group(1).upper()
    return "US"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="抓取 TikTok Creative Center 热门标签榜单")
    parser.add_argument(
        "--country",
        default="auto",
        help="两位国家/地区代码，如 US、JP、GB；默认 auto 使用系统地区",
    )
    parser.add_argument("--days", type=int, default=7, help="统计周期（天），默认 7")
    parser.add_argument("--page-size", type=int, default=20, help="每页数量，默认 20")
    args = parser.parse_args()

    auto_country = args.country.lower() == "auto"
    country = detect_country_code() if auto_country else args.country.upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        parser.error("--country 必须是两位国家/地区代码，例如 US 或 JP")
    if args.days < 1 or args.page_size < 1:
        parser.error("--days 与 --page-size 必须大于 0")

    listener = TikTokTrendListener()
    print(f"[*] 正在通过代理拉取 TikTok {country} 区全部趋势数据...")
    results = listener.fetch_all(
        country_code=country, time_range=args.days, limit=args.page_size
    )

    # Creative Center 不一定为所有系统地区提供榜单；自动模式下回退到可用的 US 榜单。
    if not results and auto_country and country != "US":
        print(f"[!] TikTok {country} 区暂无可用趋势数据，自动改为 US 区重试...")
        country = "US"
        results = listener.fetch_all(
            country_code=country, time_range=args.days, limit=args.page_size
        )

    if results:
        print(f"\n✅ 成功获取 {len(results)} 条实时热点数据：")
        table = PrettyTable()
        table.field_names = ["排名", "标签名称", "关联视频数", "累计播放量"]
        table.align["标签名称"] = "l"
        table.align["排名"] = "r"
        table.align["关联视频数"] = "r"
        table.align["累计播放量"] = "r"
        for r in results:
            table.add_row([
                r["rank"],
                f"#{r['hashtag']}",
                r["video_count"],
                r["view_count"],
            ])
        print(table)

        listener.save_csv(results, country=country)
        listener.render_output(results)
    else:
        print("[!] 未获取到趋势数据，未生成 CSV 文件。")



