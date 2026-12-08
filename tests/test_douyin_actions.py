import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from social_media.douyin.actions import _record_audit, validate_action_request
from social_media.douyin.comments import extract_aweme_id


VIDEO_ID = "7680823393192529174"


class DouyinActionValidationTests(unittest.TestCase):
    def test_live_search_timestamp_is_not_treated_as_video_id(self):
        live_url = (
            "https://live.douyin.com/579979301309?from_search=true&"
            "search_id=202609171611075B2C33B58540E0AC3DE0&"
            "search_result_id=7686363932163984640"
        )
        with self.assertRaisesRegex(ValueError, "未能解析抖音视频 ID"):
            extract_aweme_id(live_url)
        self.assertEqual(
            extract_aweme_id(
                "https://www.douyin.com/jingxuan?modal_id=7673047948929912064"
            ),
            "7673047948929912064",
        )

    def test_confirmation_is_mandatory(self):
        with self.assertRaisesRegex(ValueError, "人工确认"):
            validate_action_request("like", VIDEO_ID, confirmed=False)

    def test_video_actions_canonicalize_one_video(self):
        target, text = validate_action_request(
            "like", f"https://www.douyin.com/video/{VIDEO_ID}", confirmed=True,
        )
        self.assertEqual(target, f"https://www.douyin.com/video/{VIDEO_ID}")
        self.assertEqual(text, "")
        with self.assertRaisesRegex(ValueError, "不应携带文本"):
            validate_action_request("favorite", VIDEO_ID, "不应发送", confirmed=True)

    def test_comment_requires_text_and_enforces_limit(self):
        with self.assertRaisesRegex(ValueError, "必须填写"):
            validate_action_request("comment", VIDEO_ID, confirmed=True)
        target, text = validate_action_request(
            "comment", VIDEO_ID, "  测试评论  ", confirmed=True,
        )
        self.assertEqual(target, f"https://www.douyin.com/video/{VIDEO_ID}")
        self.assertEqual(text, "测试评论")
        with self.assertRaisesRegex(ValueError, "最多 200"):
            validate_action_request("comment", VIDEO_ID, "字" * 201, confirmed=True)

    def test_direct_message_requires_profile_url(self):
        target, text = validate_action_request(
            "direct_message", "https://www.douyin.com/user/MS4w.TEST?from_tab_name=main",
            "你好", confirmed=True,
        )
        self.assertEqual(target, "https://www.douyin.com/user/MS4w.TEST")
        self.assertEqual(text, "你好")
        with self.assertRaisesRegex(ValueError, "用户主页链接"):
            validate_action_request("direct_message", VIDEO_ID, "你好", confirmed=True)

    def test_live_chat_accepts_only_live_room(self):
        target, text = validate_action_request(
            "live_chat", "https://live.douyin.com/123456789", "编号 8", confirmed=True,
        )
        self.assertEqual(target, "https://live.douyin.com/123456789")
        self.assertEqual(text, "编号 8")
        with self.assertRaisesRegex(ValueError, "最多 50"):
            validate_action_request(
                "live_chat", "123456789", "弹" * 51, confirmed=True,
            )

    def test_audit_log_does_not_store_plaintext(self):
        secret_text = "这段正文不应出现在日志里"
        with tempfile.TemporaryDirectory() as directory:
            with patch("social_media.douyin.actions.LOG_ROOT", Path(directory)):
                _record_audit("comment", f"https://www.douyin.com/video/{VIDEO_ID}", secret_text, "executed")
            record = json.loads(
                (Path(directory) / "douyin_actions.jsonl").read_text(encoding="utf-8")
            )
        self.assertNotIn(secret_text, json.dumps(record, ensure_ascii=False))
        self.assertEqual(record["text_length"], len(secret_text))
        self.assertEqual(len(record["text_sha256"]), 64)


class DouyinActionApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_action_text_is_ephemeral_not_persisted_with_task(self):
        import core.app as app_module

        sent_text = "只在当前进程内存在"
        request = app_module.ScrapeRequest(
            platform="douyin",
            mode="comment",
            login_type="browser_profile",
            inputs=[f"https://www.douyin.com/video/{VIDEO_ID}"],
            options={"confirm_write": True, "action_text": sent_text},
        )
        captured_tasks = []
        with (
            patch.object(app_module, "_set_task", side_effect=captured_tasks.append),
            patch.object(app_module.PLATFORM_EXECUTOR, "submit") as submit,
        ):
            response = await app_module.start_task(request)

        task_id = response["task_id"]
        try:
            self.assertEqual(len(captured_tasks), 1)
            task = captured_tasks[0]
            self.assertNotIn("action_text", task.options)
            self.assertEqual(task.options["action_text_length"], len(sent_text))
            self.assertEqual(
                app_module.EPHEMERAL_TASK_OPTIONS[task_id]["action_text"], sent_text,
            )
            submit.assert_called_once_with("douyin", app_module.batch_runner, task_id)
        finally:
            app_module._drop_ephemeral_options(task_id)

    async def test_action_rejects_cookie_login_and_multiple_targets(self):
        import core.app as app_module

        bad_login = app_module.ScrapeRequest(
            platform="douyin", mode="like", login_type="configured_cookie",
            inputs=[VIDEO_ID], options={"confirm_write": True},
        )
        response = await app_module.start_task(bad_login)
        self.assertEqual(response.status_code, 400)
        self.assertIn("浏览器登录态", response.body.decode("utf-8"))

        multiple = app_module.ScrapeRequest(
            platform="douyin", mode="like", login_type="browser_profile",
            inputs=[VIDEO_ID, "7680823393192529175"],
            options={"confirm_write": True},
        )
        response = await app_module.start_task(multiple)
        self.assertEqual(response.status_code, 400)
        self.assertIn("只能提交一个目标", response.body.decode("utf-8"))

    async def test_live_url_cannot_enter_comment_collection(self):
        import core.app as app_module

        request = app_module.ScrapeRequest(
            platform="douyin", mode="detail", login_type="configured_cookie",
            include_comments=True,
            inputs=[(
                "https://live.douyin.com/579979301309?from_search=true&"
                "search_id=202609171611075B2C33B58540E0AC3DE0&"
                "search_result_id=7686363932163984640"
            )],
        )
        response = await app_module.start_task(request)
        self.assertEqual(response.status_code, 400)
        self.assertIn("未能解析抖音视频 ID", response.body.decode("utf-8"))


if __name__ == "__main__":
    unittest.main()
