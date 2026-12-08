import random
import time
from loguru import logger
import requests
from common.env import cookie_dict


headers = {
    "Accept": "application/json",
    "Accept-Language": "zh-CN,zh;q=0.9",
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "Content-Type": "application/json",
    "Origin": "https://www.kuaishou.com",
    "Pragma": "no-cache",
    "Referer": "https://www.kuaishou.com/profile/3x5ry3znkr3zi8s?source=SEARCH",
    "Sec-Fetch-Dest": "empty",
    "Sec-Fetch-Mode": "cors",
    "Sec-Fetch-Site": "same-origin",
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/153.0.0.0 Safari/537.36",
    "kww": "PnGU+9+Y8008S+nH0U+0mjPf8fP08f+98f+nLlwnrIP9+Sw/ZFGfzY+eGlGf+f+e4SGfbYP0QfGnLFwBLU80mYGA8Sw/GFGAq98/Z9GAbDwBHlG0cM+AGU8eDhPepj808D+ArF8nGU80bDwer980PU+/+j8eP7+AbSP/pY+/+0G0c7GAZAw/pDweQD+9bfPBLIPe8SPfQSPfLU+nrFPAD7Gc==",
    "profile_referer": "https://www.kuaishou.com/search/%E9%87%91%E5%96%84%E9%9B%85",
    "sec-ch-ua": "\"Google Chrome\";v=\"153\", \"Not_A Brand\";v=\"8\", \"Chromium\";v=\"153\"",
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": "\"Windows\""
}
url = 'https://www.kuaishou.com/rest/v/profile/feed'
params = {
    "__NS_hxfalcon": "HUDR_sFnX-DtsGEFXsbDPTXTMP-sk0is6A6ZH7E4jlryNsQCuNZZRdSj1s8iIQL_GyIl1qEaCKXZ1Qul4A0B9srS50qlqmo1ekhckPk6DAhrslMP3hB67Z7lgc3p-2cIjWWAFDvwEW07A27rCNhYIzhKdDXvJ7k1ZiNdT-bUnhQif$HE_9c831b7e7cd8deed7977d6912091cc63cad6d7d7d7d60a4f7b6dc45ff26f111fa7b177d64c81e90dac81e93fd7",
    "caver": "2"
}
user_id = "3x53jve2wmk2g32"


def main():
    cookies = cookie_dict("KUAISHOU_COOKIE")
    pcursor = ""
    page = 1
    total_videos = 0

    session = requests.Session()

    while True:
        payload = {"user_id": user_id, "pcursor": pcursor, "page": "profile"}

        try:
            response = session.post(
                url,
                headers=headers,
                cookies=cookies,
                params=params,
                json=payload,
                timeout=15,
            )

            if response.status_code != 200:
                logger.error(f"[!] HTTP 请求失败，状态码: {response.status_code}")
                break

            data = response.json()

            # 判断业务返回值状态
            if data.get("result") != 1:
                logger.warning(f"[!] 接口返回业务错误: {data}")
                break

            feeds = data.get("feeds", [])
            if not feeds:
                logger.debug("[*] 当前页未拉取到作品，可能已全部抓取完毕或被风控过滤。")
                break

            for item in feeds:
                photo = item.get("photo", {})
                caption = photo.get("caption", "").replace("\n", " ")
                photo_urls = photo.get("photoUrls", [])
                video_url = photo_urls[0].get("url") if photo_urls else "无视频链接"

                total_videos += 1
                logger.info(
                    f"[{total_videos}] {photo.get('id', '-')}"
                    f" | {caption} -> {video_url}"
                )

            # 提取下一页的 pcursor
            next_cursor = data.get("pcursor")
            logger.success(
                f"[*] 第 {page} 页抓取完成（共 {len(feeds)} 条），Next pcursor:"
                f" {next_cursor}"
            )

            if (
                not next_cursor
                or next_cursor == "no_more"
                or next_cursor == pcursor
            ):
                logger.info(
                    f"\n[✓] 主页视频已全部抓取完毕！累计采集: {total_videos} 个作品。"
                )
                break

            pcursor = next_cursor
            page += 1

            time.sleep(random.uniform(1.5, 3.0))

        except requests.exceptions.RequestException as e:
            logger.warning(f"[!] 网络请求异常: {e}")
            break
        except Exception as e:
            logger.debug(f"[!] 数据解析异常: {e}")
            break


if __name__ == "__main__":
    main()
