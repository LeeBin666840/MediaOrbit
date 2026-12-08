import json
import unittest

from common.input_normalizer import normalize_platform_input, public_xhs_url
from social_media.xiaohongshu.collector import (
    extract_note_id,
    extract_user_id,
    normalize_comment,
    normalize_note,
    parse_note_html,
)


NOTE_ID = "66abcdef1234567890abcdef"
USER_ID = "5fabcdef1234567890abcdef"


class XiaohongshuCollectorTests(unittest.TestCase):
    def test_extract_xhs_ids(self):
        self.assertEqual(extract_note_id(NOTE_ID), NOTE_ID)
        self.assertEqual(
            extract_note_id(f"https://www.xiaohongshu.com/explore/{NOTE_ID}?xsec_token=private"),
            NOTE_ID,
        )
        self.assertEqual(extract_user_id(USER_ID), USER_ID)
        self.assertEqual(
            extract_user_id(f"https://www.xiaohongshu.com/user/profile/{USER_ID}?xsec_token=private"),
            USER_ID,
        )
        with self.assertRaises(ValueError):
            extract_note_id("https://www.xiaohongshu.com/explore/not-an-id")

    def test_input_normalizer_detects_links_and_preserves_plain_ids(self):
        mode, value, _ = normalize_platform_input(
            "xhs", "search", f"https://www.xiaohongshu.com/explore/{NOTE_ID}?xsec_token=private"
        )
        self.assertEqual(mode, "detail")
        self.assertIn(NOTE_ID, value)
        self.assertEqual(normalize_platform_input("xhs", "detail", NOTE_ID)[:2], ("detail", NOTE_ID))
        self.assertEqual(normalize_platform_input("xhs", "creator", USER_ID)[:2], ("creator", USER_ID))

    def test_creator_share_link_keeps_token_for_navigation_but_not_logs(self):
        url = f"https://www.xiaohongshu.com/user/profile/{USER_ID}?xsec_token=private&xsec_source=pc_search"
        mode, target, correction = normalize_platform_input('xhs', 'search', url)
        self.assertEqual(mode, 'creator')
        self.assertEqual(target, url)
        self.assertNotIn('private', correction)
        self.assertNotIn('private', public_xhs_url(url))
        self.assertIn('xsec_source=pc_search', public_xhs_url(url))

    def test_normalize_note_redacts_token_and_builds_media(self):
        content, creator, media = normalize_note({
            "noteCard": {
                "noteId": NOTE_ID,
                "displayTitle": "测试笔记",
                "desc": "正文",
                "xsec_token": "must-not-leak",
                "user": {"userId": USER_ID, "nickname": "作者"},
                "interactInfo": {"likedCount": "12", "commentCount": "3"},
                "imageList": [{"urlDefault": "https://example.com/a.jpg"}],
            }
        }, task_id="task-1", keyword="测试")

        self.assertEqual(content["remote_id"], NOTE_ID)
        self.assertEqual(content["metrics"]["liked_count"], 12)
        self.assertEqual(content["raw"]["noteCard"]["xsec_token"], "[REDACTED]")
        self.assertEqual(creator["remote_id"], USER_ID)
        self.assertEqual(media[0]["content_remote_id"], NOTE_ID)

    def test_normalize_comment_keeps_parent_relation(self):
        record = normalize_comment({
            "id": "comment-1",
            "content": "很好看",
            "like_count": "7",
            "sub_comment_count": 2,
            "create_time": 1_700_000_000_000,
            "user_info": {"user_id": USER_ID, "nickname": "评论者"},
        }, note_id=NOTE_ID, task_id="task-1", parent_id="root-1")

        self.assertEqual(record["content_remote_id"], NOTE_ID)
        self.assertEqual(record["parent_remote_id"], "root-1")
        self.assertEqual(record["published_ts"], 1_700_000_000)
        self.assertEqual(record["creator_name"], "评论者")

    def test_parse_note_html_uses_initial_state(self):
        state = {
            "note": {
                "noteDetailMap": {
                    NOTE_ID: {
                        "note": {
                            "noteId": NOTE_ID,
                            "title": "来自状态数据",
                            "desc": "详情",
                            "user": {"userId": USER_ID, "nickname": "作者"},
                            "imageList": [{"url": "https://example.com/full.jpg"}],
                        }
                    }
                }
            }
        }
        html = (
            "<html><head></head><body><script>window.__INITIAL_STATE__="
            + json.dumps(state, ensure_ascii=False)
            + ";</script></body></html>"
        )
        content, creator, media = parse_note_html(
            html, note_id=NOTE_ID, source_url="ignored", keyword="kw", task_id="task-1"
        )

        self.assertEqual(content["title"], "来自状态数据")
        self.assertEqual(creator["name"], "作者")
        self.assertEqual(media[0]["remote_url"], "https://example.com/full.jpg")


if __name__ == "__main__":
    unittest.main()
