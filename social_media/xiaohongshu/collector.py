"""小红书浏览器采集器。

只使用项目自己的 DrissionPage 登录态和页面公开返回的数据：

* 搜索结果标准化入库；
* 单条笔记详情及一级/二级评论采集；
* 创作者主页笔记列表采集。

登录 Cookie、xsec_token 和请求签名不会写入统一数据库或导出文件。
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlparse

from parsel import Selector

from core.content_repository import ContentRepository


NOTE_ID_RE = re.compile(r"(?:/explore/|/discovery/item/)([0-9a-fA-F]{24})")
USER_ID_RE = re.compile(r"/user/profile/([0-9a-fA-F]{24})")
PLAIN_ID_RE = re.compile(r"^[0-9a-fA-F]{24}$")
SENSITIVE_KEYS = {
    "cookie", "cookies", "authorization", "token", "access_token", "refresh_token",
    "web_session", "xsec_token", "x_s", "x_t", "x_s_common", "password", "secret",
}


def extract_note_id(value: str) -> str:
    """从笔记 ID 或详情链接提取 24 位 ID。"""
    value = (value or "").strip()
    if PLAIN_ID_RE.fullmatch(value):
        return value
    match = NOTE_ID_RE.search(value)
    if not match:
        raise ValueError("无法识别小红书笔记 ID，请输入完整笔记链接或 24 位笔记 ID")
    return match.group(1)


def extract_user_id(value: str) -> str:
    """从用户 ID 或主页链接提取 24 位 ID。"""
    value = (value or "").strip()
    if PLAIN_ID_RE.fullmatch(value):
        return value
    match = USER_ID_RE.search(value)
    if not match:
        raise ValueError("无法识别小红书用户 ID，请输入完整主页链接或 24 位用户 ID")
    return match.group(1)


def canonical_note_url(note_id: str) -> str:
    return f"https://www.xiaohongshu.com/explore/{note_id}"


def canonical_user_url(user_id: str) -> str:
    return f"https://www.xiaohongshu.com/user/profile/{user_id}"


def _safe_raw(value: Any) -> Any:
    if isinstance(value, dict):
        result = {}
        for key, child in value.items():
            normalized = str(key).lower().replace("-", "_")
            result[key] = "[REDACTED]" if normalized in SENSITIVE_KEYS else _safe_raw(child)
        return result
    if isinstance(value, list):
        return [_safe_raw(item) for item in value]
    return value


def _first(row: dict, *keys: str, default: Any = "") -> Any:
    for key in keys:
        value = row.get(key)
        if value not in (None, "", [], {}):
            return value
    return default


def _int(value: Any) -> int:
    try:
        return int(float(value or 0))
    except (TypeError, ValueError):
        return 0


def _timestamp(value: Any) -> int:
    result = _int(value)
    return result // 1000 if result > 10_000_000_000 else result


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _unwrap_note(value: dict) -> dict:
    for key in ("noteCard", "note_card", "note", "noteData", "note_data"):
        child = value.get(key)
        if isinstance(child, dict):
            return child
    return value


def _image_urls(note: dict) -> list[str]:
    urls: list[str] = []
    images = _list(_first(note, "imageList", "image_list", "images", default=[]))
    for image in images:
        if isinstance(image, str):
            candidates = [image]
        else:
            image = _dict(image)
            candidates = [
                _first(image, "urlDefault", "url_default", "urlPre", "url_pre", "url"),
                *[
                    _first(_dict(info), "url", "urlDefault", "url_default")
                    for info in _list(_first(image, "infoList", "info_list", default=[]))
                ],
            ]
        for candidate in candidates:
            if isinstance(candidate, str) and candidate.startswith("http") and candidate not in urls:
                urls.append(candidate)
    return urls


def _video_urls(note: dict) -> list[str]:
    """只提取显式视频字段中的 HTTP 地址，避免把埋点链接误当媒体。"""
    urls: list[str] = []
    video = _dict(note.get("video"))

    def visit(value: Any, depth: int = 0) -> None:
        if depth > 8:
            return
        if isinstance(value, dict):
            for key, child in value.items():
                normalized = str(key).lower()
                if isinstance(child, str) and child.startswith("http"):
                    if any(flag in normalized for flag in ("url", "master", "backup")):
                        if child not in urls:
                            urls.append(child)
                elif isinstance(child, (dict, list)):
                    visit(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                visit(child, depth + 1)

    visit(video)
    return urls


def normalize_note(value: dict, *, source_url: str = "", fallback_id: str = "",
                   keyword: str = "", task_id: str = "") -> tuple[dict, dict | None, list[dict]]:
    """将搜索卡片、主页卡片或详情对象转为统一数据记录。"""
    raw_outer = _dict(value)
    note = _unwrap_note(raw_outer)
    note_id = str(_first(note, "noteId", "note_id", "id", default=fallback_id))
    if not note_id:
        raise ValueError("笔记数据缺少 note_id")

    user = _dict(_first(note, "user", "userInfo", "user_info", default={}))
    interact = _dict(_first(note, "interactInfo", "interact_info", default={}))
    images = _image_urls(note)
    videos = _video_urls(note)
    cover = _dict(_first(note, "cover", "coverInfo", "cover_info", default={}))
    cover_url = str(_first(cover, "urlDefault", "url_default", "url", default=""))
    if not cover_url and images:
        cover_url = images[0]

    user_id = str(_first(user, "userId", "user_id", "id", "redId"))
    nickname = str(_first(user, "nickname", "nickName", "name"))
    content = {
        "platform": "xhs",
        "remote_id": note_id,
        "task_id": task_id,
        "content_type": "video" if videos else "image",
        "source_url": source_url or canonical_note_url(note_id),
        "title": str(_first(note, "displayTitle", "display_title", "title")),
        "description": str(_first(note, "desc", "description", "content")),
        "creator_remote_id": user_id,
        "creator_name": nickname,
        "cover_url": cover_url,
        "published_ts": _timestamp(_first(note, "time", "createTime", "create_time", "lastUpdateTime")),
        "keyword": keyword,
        "metrics": {
            "liked_count": _int(_first(interact, "likedCount", "liked_count", "likeCount")),
            "collected_count": _int(_first(interact, "collectedCount", "collected_count", "collectCount")),
            "comment_count": _int(_first(interact, "commentCount", "comment_count")),
            "shared_count": _int(_first(interact, "shareCount", "sharedCount", "share_count")),
        },
        "raw": _safe_raw(raw_outer),
    }
    creator = None
    if user_id:
        creator = {
            "platform": "xhs", "remote_id": user_id, "task_id": task_id,
            "name": nickname, "profile_url": canonical_user_url(user_id),
            "avatar_url": str(_first(user, "avatar", "image", "avatarUrl")),
            "bio": str(_first(user, "desc", "description")),
            "metrics": {}, "raw": _safe_raw(user),
        }

    media: list[dict] = []
    for index, url in enumerate(images):
        media.append({
            "platform": "xhs", "remote_id": f"{note_id}_image_{index}",
            "task_id": task_id, "content_remote_id": note_id,
            "media_type": "image", "remote_url": url, "local_path": "",
            "raw": {},
        })
    for index, url in enumerate(videos):
        media.append({
            "platform": "xhs", "remote_id": f"{note_id}_video_{index}",
            "task_id": task_id, "content_remote_id": note_id,
            "media_type": "video", "remote_url": url, "local_path": "",
            "raw": {},
        })
    return content, creator, media


def normalize_comment(value: dict, *, note_id: str, task_id: str,
                      parent_id: str = "") -> dict:
    item = _dict(value)
    user = _dict(_first(item, "userInfo", "user_info", "user", default={}))
    comment_id = str(_first(item, "id", "commentId", "comment_id"))
    return {
        "platform": "xhs", "remote_id": comment_id, "task_id": task_id,
        "content_remote_id": note_id,
        "parent_remote_id": parent_id,
        "creator_remote_id": str(_first(user, "userId", "user_id", "id")),
        "creator_name": str(_first(user, "nickname", "nickName", "name")),
        "text": str(_first(item, "content", "text")),
        "like_count": _int(_first(item, "likeCount", "like_count")),
        "sub_comment_count": _int(_first(item, "subCommentCount", "sub_comment_count")),
        "published_ts": _timestamp(_first(item, "createTime", "create_time")),
        "ip_location": str(_first(item, "ipLocation", "ip_location")),
        "raw": _safe_raw(item),
    }


def _extract_initial_state(html: str) -> dict:
    markers = ("window.__INITIAL_STATE__=", "window.__INITIAL_STATE__ =")
    for marker in markers:
        start = html.find(marker)
        if start < 0:
            continue
        start += len(marker)
        end = html.find("</script>", start)
        if end < 0:
            continue
        text = html[start:end].strip().rstrip(";")
        try:
            return json.loads(text.replace("undefined", "null"))
        except json.JSONDecodeError:
            continue
    return {}


def _note_candidate(state: Any, note_id: str) -> dict:
    candidates: list[tuple[int, dict]] = []

    def visit(value: Any, depth: int = 0) -> None:
        if depth > 14:
            return
        if isinstance(value, dict):
            row = _unwrap_note(value)
            row_id = str(_first(row, "noteId", "note_id", "id"))
            score = sum(key in row for key in ("title", "displayTitle", "desc", "imageList", "video", "user", "interactInfo"))
            if row_id == note_id:
                score += 20
            if score >= 3:
                candidates.append((score, value))
            if note_id in value and isinstance(value[note_id], dict):
                candidates.append((30, value[note_id]))
            for child in value.values():
                if isinstance(child, (dict, list)):
                    visit(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                visit(child, depth + 1)

    visit(state)
    return max(candidates, key=lambda item: item[0])[1] if candidates else {}


def parse_note_html(html: str, *, note_id: str, source_url: str,
                    keyword: str, task_id: str) -> tuple[dict, dict | None, list[dict]]:
    state = _extract_initial_state(html)
    candidate = _note_candidate(state, note_id)
    if candidate:
        return normalize_note(
            candidate, source_url=canonical_note_url(note_id), fallback_id=note_id,
            keyword=keyword, task_id=task_id,
        )

    selector = Selector(text=html)
    title = selector.css('meta[property="og:title"]::attr(content)').get() or ""
    description = (
        selector.css('meta[property="og:description"]::attr(content)').get()
        or selector.css('meta[name="description"]::attr(content)').get()
        or ""
    )
    images = selector.css('meta[property="og:image"]::attr(content)').getall()
    fallback = {
        "id": note_id, "title": title, "desc": description,
        "imageList": [{"url": url} for url in images],
    }
    return normalize_note(
        fallback, source_url=canonical_note_url(note_id), fallback_id=note_id,
        keyword=keyword, task_id=task_id,
    )


def _packet_body(packet: Any) -> dict:
    try:
        body = packet.response.body
    except Exception:
        return {}
    if isinstance(body, dict):
        return body
    if isinstance(body, (bytes, bytearray)):
        body = body.decode("utf-8", errors="replace")
    if isinstance(body, str):
        try:
            value = json.loads(body)
            return value if isinstance(value, dict) else {}
        except json.JSONDecodeError:
            return {}
    return {}


def _packet_url(packet: Any) -> str:
    try:
        return str(packet.request.url or "")
    except Exception:
        return ""


def _save_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(_safe_raw(value), ensure_ascii=False, indent=2), encoding="utf-8")


def _append_jsonl(path: Path, rows: Iterable[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        for row in rows:
            stream.write(json.dumps(_safe_raw(row), ensure_ascii=False) + "\n")


class XhsBrowserCollector:
    def __init__(self, dp: Any, *, task_id: str, keyword: str, output_dir: str,
                 emit_log: Callable[[str, str], None]):
        self.dp = dp
        self.task_id = task_id
        self.keyword = keyword
        self.output_dir = Path(output_dir)
        self.emit_log = emit_log
        self.repository = ContentRepository()
        self._seen_comments: set[str] = set()

    def _reset_listener(self, target: str) -> None:
        try:
            self.dp.listen.stop()
        except Exception:
            pass
        self.dp.listen.start(target)

    def _check_security_page(self) -> None:
        try:
            blocked = self.dp.ele("text:安全验证") or self.dp.ele("text:验证码")
        except Exception:
            blocked = False
        if not blocked:
            return
        self.emit_log("WARNING", "检测到安全验证，请在浏览器中人工完成，最长等待 180 秒")
        deadline = time.time() + 180
        while time.time() < deadline:
            time.sleep(2)
            try:
                if not (self.dp.ele("text:安全验证") or self.dp.ele("text:验证码")):
                    self.emit_log("INFO", "安全验证已完成，继续采集")
                    return
            except Exception:
                return
        raise TimeoutError("等待小红书安全验证超时")

    def _save_note(self, value: dict, *, source_url: str = "", fallback_id: str = "") -> str:
        content, creator, media = normalize_note(
            value, source_url=source_url, fallback_id=fallback_id,
            keyword=self.keyword, task_id=self.task_id,
        )
        self.repository.upsert_content(content)
        if creator:
            self.repository.upsert_creator(creator)
        for item in media:
            self.repository.upsert_media(item)
        return content["remote_id"]

    def save_search_item(self, value: dict) -> None:
        note = _unwrap_note(_dict(value))
        note_id = str(_first(note, "noteId", "note_id", "id"))
        if not note_id:
            return
        self._save_note(value, source_url=canonical_note_url(note_id), fallback_id=note_id)

    def collect_detail(self, value: str, *, include_comments: bool,
                       include_sub_comments: bool) -> int:
        note_id = extract_note_id(value)
        target_url = value.strip() if urlparse(value.strip()).scheme else canonical_note_url(note_id)
        if include_comments:
            # 使用较宽的监听条件，同时接收一级 comment/page 与二级 comment/sub/page。
            self._reset_listener("comment")
        else:
            try:
                self.dp.listen.stop()
            except Exception:
                pass
        self.emit_log("INFO", f"打开小红书笔记: {note_id}")
        self.dp.get(target_url)
        time.sleep(2)
        self._check_security_page()

        content, creator, media = parse_note_html(
            str(self.dp.html or ""), note_id=note_id,
            source_url=canonical_note_url(note_id), keyword=self.keyword,
            task_id=self.task_id,
        )
        self.repository.upsert_content(content)
        if creator:
            self.repository.upsert_creator(creator)
        for item in media:
            self.repository.upsert_media(item)
        _save_json(self.output_dir / "note.json", content)
        self.emit_log("INFO", f"笔记详情已保存: {content.get('title') or note_id}")

        if not include_comments:
            return 1
        comment_count = self._collect_comments(note_id, include_sub_comments)
        self.emit_log("INFO", f"评论采集完成，共保存 {comment_count} 条（已自动去重）")
        return comment_count

    def _store_comments(self, values: Iterable[dict], *, note_id: str,
                        parent_id: str = "", include_embedded: bool = True) -> int:
        saved: list[dict] = []
        for value in values:
            if not isinstance(value, dict):
                continue
            record = normalize_comment(
                value, note_id=note_id, task_id=self.task_id, parent_id=parent_id
            )
            comment_id = record["remote_id"]
            if not record["parent_remote_id"]:
                derived_parent = str(_first(
                    value, "rootCommentId", "root_comment_id",
                    "parentCommentId", "parent_comment_id",
                ))
                if derived_parent and derived_parent != comment_id:
                    record["parent_remote_id"] = derived_parent
            if not comment_id or comment_id in self._seen_comments:
                continue
            self._seen_comments.add(comment_id)
            self.repository.upsert_comment(record)
            saved.append(record)
            if include_embedded:
                children = _list(_first(value, "subComments", "sub_comments", default=[]))
                self._store_comments(
                    children, note_id=note_id, parent_id=comment_id,
                    include_embedded=False,
                )
        if saved:
            _append_jsonl(self.output_dir / "comments.jsonl", saved)
        return len(saved)

    def _consume_comment_packet(self, packet: Any, note_id: str, *,
                                include_embedded: bool = True) -> tuple[int, bool, str]:
        body = _packet_body(packet)
        data = _dict(body.get("data"))
        values = _list(_first(data, "comments", "commentList", "comment_list", default=[]))
        packet_url = _packet_url(packet)
        parent_id = ""
        if "sub" in packet_url:
            query = urlparse(packet_url).query
            match = re.search(r"(?:root_comment_id|comment_id)=([^&]+)", query)
            parent_id = match.group(1) if match else ""
        count = self._store_comments(
            values, note_id=note_id, parent_id=parent_id,
            include_embedded=include_embedded,
        )
        has_more = bool(_first(data, "hasMore", "has_more", default=False))
        cursor = str(_first(data, "cursor", "nextCursor", "next_cursor"))
        return count, has_more, cursor

    @staticmethod
    def _is_comment_packet(packet: Any) -> bool:
        path = urlparse(_packet_url(packet)).path.lower()
        return "/comment/page" in path or "/comment/sub/page" in path

    def _scroll_for_comments(self, cursor: str = "") -> None:
        if cursor:
            try:
                target = self.dp.ele(f"css:#comment-{cursor}")
                if target:
                    self.dp.scroll.to_see(target)
                    time.sleep(1)
                    return
            except Exception:
                pass
        try:
            self.dp.run_js("window.scrollBy(0, Math.max(700, window.innerHeight * 0.8));")
        except Exception:
            pass
        time.sleep(1)

    def _collect_comments(self, note_id: str, include_sub_comments: bool) -> int:
        self._seen_comments.clear()
        try:
            self.dp.run_js("window.scrollTo(0, document.body.scrollHeight);")
        except Exception:
            pass
        time.sleep(2)

        misses = 0
        page = 0
        while page < 200:
            packet = self.dp.listen.wait(timeout=8)
            if not packet:
                misses += 1
                if misses >= 3:
                    break
                self._scroll_for_comments()
                continue
            if not self._is_comment_packet(packet):
                continue
            misses = 0
            page += 1
            count, has_more, cursor = self._consume_comment_packet(
                packet, note_id, include_embedded=include_sub_comments
            )
            self.emit_log("INFO", f"评论第 {page} 页：新增 {count} 条")
            if not has_more:
                break
            self._scroll_for_comments(cursor)

        if include_sub_comments:
            self._expand_sub_comments(note_id)
        return len(self._seen_comments)

    def _expand_sub_comments(self, note_id: str) -> None:
        """通过页面“展开回复”动作触发带签名的二级评论请求。"""
        self.emit_log("INFO", "开始展开二级评论；页面结构变化时会保留已抓到的回复")
        no_button_rounds = 0
        clicks = 0
        while clicks < 200 and no_button_rounds < 3:
            try:
                buttons = self.dp.eles(
                    'xpath://*[contains(normalize-space(.),"展开") and '
                    'contains(normalize-space(.),"回复")]'
                )
                buttons = [button for button in buttons if 0 < len((button.text or "").strip()) < 40]
            except Exception:
                buttons = []
            if not buttons:
                no_button_rounds += 1
                self._scroll_for_comments()
                continue
            no_button_rounds = 0
            progressed = False
            for button in buttons[:20]:
                if clicks >= 200:
                    break
                try:
                    self.dp.scroll.to_see(button)
                    button.click()
                    clicks += 1
                    packet = self.dp.listen.wait(timeout=5)
                    if packet and self._is_comment_packet(packet):
                        before = len(self._seen_comments)
                        self._consume_comment_packet(packet, note_id)
                        progressed = progressed or len(self._seen_comments) > before
                except Exception:
                    continue
            if not progressed:
                no_button_rounds += 1
        self.emit_log("INFO", f"二级评论展开动作完成，共点击 {clicks} 次")

    def collect_creator(self, value: str, *, max_items: int,
                        on_note: Callable[[dict], None] | None = None) -> int:
        user_id = extract_user_id(value)
        target_url = value.strip() if urlparse(value.strip()).scheme else canonical_user_url(user_id)
        self._reset_listener("user_posted")
        self.emit_log("INFO", f"打开小红书创作者主页: {user_id}")
        self.dp.get(target_url)
        time.sleep(2)
        self._check_security_page()

        name = ""
        bio = ""
        avatar = ""
        try:
            element = self.dp.ele(".user-name")
            name = element.text if element else ""
            element = self.dp.ele(".user-desc")
            bio = element.text if element else ""
            element = self.dp.ele("css:.user-avatar img")
            avatar = element.attr("src") if element else ""
        except Exception:
            pass
        self.repository.upsert_creator({
            "platform": "xhs", "remote_id": user_id, "task_id": self.task_id,
            "name": name, "profile_url": canonical_user_url(user_id),
            "avatar_url": avatar, "bio": bio, "metrics": {}, "raw": {},
        })

        seen: set[str] = set()
        misses = 0
        page = 0
        while len(seen) < max_items and page < 100:
            packet = self.dp.listen.wait(timeout=8)
            if not packet:
                misses += 1
                if misses >= 3:
                    break
                self._scroll_creator()
                continue
            misses = 0
            page += 1
            data = _dict(_packet_body(packet).get("data"))
            notes = _list(_first(data, "notes", "items", default=[]))
            page_count = 0
            for item in notes:
                if len(seen) >= max_items:
                    break
                try:
                    note = _unwrap_note(_dict(item))
                    note_id = str(_first(note, "noteId", "note_id", "id"))
                    if not note_id or note_id in seen:
                        continue
                    seen.add(note_id)
                    self._save_note(item, source_url=canonical_note_url(note_id), fallback_id=note_id)
                    page_count += 1
                    if on_note is not None:
                        on_note(item)
                except TimeoutError:
                    raise
                except Exception as error:
                    self.emit_log("WARNING", f"跳过无法解析的主页笔记: {error}")
            self.emit_log("INFO", f"主页第 {page} 页：新增 {page_count} 篇笔记")
            has_more = bool(_first(data, "hasMore", "has_more", default=True))
            if not has_more or not notes:
                break
            self._scroll_creator()

        _save_json(self.output_dir / "creator.json", {
            "user_id": user_id, "name": name, "bio": bio,
            "profile_url": canonical_user_url(user_id), "note_count": len(seen),
        })
        return len(seen)

    def _scroll_creator(self) -> None:
        try:
            self.dp.run_js("window.scrollBy(0, Math.max(900, window.innerHeight));")
        except Exception:
            pass
        time.sleep(1.2)
