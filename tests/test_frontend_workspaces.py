import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

import core.app as app_module
from core.app import app
from core.base import TaskInfo


class FrontendWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)

    def test_home_links_to_distinct_domestic_workspaces(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        for path in (
            "/xhs", "/douyin", "/workspace/channels", "/workspace/bilibili",
            "/workspace/kuaishou", "/workspace/weibo", "/workspace/tieba",
            "/workspace/zhihu",
        ):
            self.assertIn(f'href="{path}"', response.text)

    def test_home_exposes_video_first_launcher_and_downloader_enhancement(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        self.assertIn('id="portalLauncher"', response.text)
        self.assertIn('VIDEO-FIRST WORKFLOW', response.text)
        self.assertIn('通用视频下载增强', response.text)
        self.assertIn('github.com/x-haose/hs-dlx/releases/latest', response.text)
        self.assertIn('/static/portal.css?', response.text)
        self.assertIn('class="orbit-quick-dock"', response.text)
        self.assertIn('class="orbit-telemetry-strip"', response.text)
        self.assertIn('id="portalDirectParseBtn"', response.text)
        self.assertIn('id="universalDrawer"', response.text)

    def test_account_health_and_keepalive_endpoints(self):
        res = self.client.get("/api/health/accounts")
        self.assertEqual(res.status_code, 200)
        data = res.json()["data"]
        self.assertEqual(data["summary"]["total"], 13)
        self.assertEqual(len(data["platforms"]), 13)

        cfg = self.client.post("/api/health/keepalive/config", json={"enabled": True, "interval_minutes": 45})
        self.assertEqual(cfg.status_code, 200)
        self.assertEqual(cfg.json()["data"]["interval_minutes"], 45)

        bad_cookie = self.client.post("/api/health/cookie/bilibili", json={"cookie": "not-a-cookie"})
        self.assertEqual(bad_cookie.status_code, 400)

        xhs_page = self.client.get("/xhs")
        self.assertEqual(xhs_page.status_code, 200)
        for marker in (
            'class="ch-ws-sidebar"',
            'id="health-matrix"',
            'id="runProxyProbeBtn"',
            'id="keepaliveToggle"',
            'id="reloginModal"',
            'id="taskScopeToggleBtn"',
            '/workspace/channels',
        ):
            self.assertIn(marker, xhs_page.text)

        channels_page = self.client.get("/workspace/channels")
        self.assertEqual(channels_page.status_code, 200)
        self.assertIn("微信视频号内容工作台", channels_page.text)
        self.assertIn('data-locked-platform="channels"', channels_page.text)

        from social_media.channels.crawler import extract_post_record, parse_channels_payload
        posts, comments = parse_channels_payload({
            "data": {
                "list": [{
                    "objectId": "14567890123",
                    "nickname": "视频号测试作者",
                    "readCount": 1200,
                    "likeCount": 88,
                    "desc": {"description": "视频号测试作品", "media": [{"url": "https://finder.video.qq.com/a.mp4", "thumbUrl": "https://finder.video.qq.com/c.jpg"}]},
                }],
                "commentList": [{"commentId": "c1", "commentNickname": "路人", "commentContent": "好看", "commentLikeCount": 5}],
            }
        })
        self.assertEqual(len(posts), 1)
        self.assertEqual(len(comments), 1)
        rec = extract_post_record(posts[0], task_id="t1", keyword="test")
        self.assertEqual(rec["platform"], "channels")
        self.assertEqual(rec["metrics"]["likes"], 88)

    def test_universal_probe_rejects_local_or_invalid_urls_and_returns_metadata(self):
        bad = self.client.post("/api/universal/probe", json={"url": "http://127.0.0.1:9000/secret"})
        self.assertEqual(bad.status_code, 400)

        fake_probe = {
            "url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "title": "Test Video",
            "uploader": "Demo",
            "duration": 212,
            "thumbnail": "https://i.ytimg.com/vi/dQw4w9WgXcQ/hqdefault.jpg",
            "extractor": "Youtube",
            "platform": "universal",
            "webpage_url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ",
            "remote_id": "dQw4w9WgXcQ",
            "has_ffmpeg": True,
            "proxy_used": "",
            "cookie_attached": False,
            "qualities": [{"id": "best", "label": "最高画质", "badge": "1080p"}],
        }
        with patch("core.universal_downloader.probe_media_url", return_value=fake_probe):
            ok = self.client.post(
                "/api/universal/probe",
                json={"url": "https://www.youtube.com/watch?v=dQw4w9WgXcQ"},
            )
        self.assertEqual(ok.status_code, 200)
        self.assertEqual(ok.json()["data"]["title"], "Test Video")

    def test_dedicated_workspaces_are_platform_locked(self):
        checks = {
            "/xhs": ("xhs", "小红书内容工作台"),
            "/douyin": ("douyin", "抖音实时内容工作台"),
            "/workspace/bilibili": ("bilibili", "哔哩哔哩内容工作台"),
            "/workspace/kuaishou": ("kuaishou", "快手内容工作台"),
            "/workspace/weibo": ("weibo", "微博舆情工作台"),
            "/workspace/tieba": ("tieba", "百度贴吧内容工作台"),
            "/workspace/zhihu": ("zhihu", "知乎内容工作台"),
        }
        for path, (platform, title) in checks.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(title, response.text)
                self.assertIn(f'data-locked-platform="{platform}"', response.text)
                self.assertIn(f"workspace-{platform}", response.text)

    def test_overseas_workspaces_use_unified_console(self):
        checks = {
            "/ins": ("ins", "Instagram 内容工作台"),
            "/tiktok": ("tiktok", "TikTok 内容工作台"),
            "/youtube": ("youtube", "YouTube 内容工作台"),
            "/facebook": ("facebook", "Facebook 内容工作台"),
            "/twitter": ("twitter", "X / Twitter 内容工作台"),
        }
        for path, (platform, title) in checks.items():
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assertIn(title, response.text)
                self.assertIn(f'data-locked-platform="{platform}"', response.text)
                self.assertIn(f"workspace-{platform}", response.text)
                self.assertIn("平台提示", response.text)

    def test_data_page_shows_assets_hero(self):
        response = self.client.get("/data")
        self.assertEqual(response.status_code, 200)
        self.assertIn("数据资产", response.text)
        self.assertIn('class="data-page"', response.text)
        self.assertIn('id="dataStatsStrip"', response.text)
        self.assertIn('id="viewGalleryBtn"', response.text)
        self.assertIn('id="dataGalleryWrap"', response.text)

    def test_console_exposes_split_workbench_telemetry_and_normalizer_preview(self):
        response = self.client.get("/console")
        self.assertEqual(response.status_code, 200)
        for marker in (
            'class="crawl-workbench-grid"',
            'id="heroTelemetryLogin"',
            'id="heroTelemetryEngine"',
            'id="inputNormalizerPreview"',
            'id="headerQuickJumpForm"',
            'data-log-filter="warn"',
            'id="dataStatsStrip"',
            'id="viewGalleryBtn"',
            '/workspace/kuaishou',
            '/workspace/tieba',
            '/workspace/zhihu',
        ):
            self.assertIn(marker, response.text)

    def test_weibo_workspace_exposes_archive_and_media_options(self):
        response = self.client.get("/workspace/weibo")
        self.assertEqual(response.status_code, 200)
        for field_id in (
            "weiboSearchType", "weiboStartDate", "weiboEndDate",
            "weiboOnlyOriginal", "weiboDownloadImages", "weiboDownloadVideos",
        ):
            self.assertIn(f'id="{field_id}"', response.text)


class TaskResultPreviewTests(unittest.IsolatedAsyncioTestCase):
    async def test_live_result_explains_room_product_and_event_counts(self):
        task = TaskInfo(
            task_id="live-preview", platform="douyin",
            keywords=["https://live.douyin.com/123456"], mode="live",
            status="completed", counts={"https://live.douyin.com/123456": 29},
        )

        class FakeRepository:
            def stats(self, **_kwargs):
                return {"content": 1, "creator": 1, "comment": 28, "media": 0}

            def list(self, dataset, **_kwargs):
                rows = {
                    "content": [{
                        "remote_id": "room-1", "content_type": "live", "title": "测试直播间",
                        "source_url": "https://live.douyin.com/123456", "metrics": {}, "raw": {},
                    }],
                    "creator": [{"remote_id": "user-1", "name": "主播", "metrics": {}, "raw": {}}],
                    "comment": [{
                        "remote_id": f"event-{index}", "text": "进入直播间",
                        "creator_name": "观众", "raw": {"type": "member"},
                    } for index in range(28)],
                    "media": [],
                }[dataset]
                return {"data": rows, "total": len(rows), "page": 1, "total_pages": 1}

        with (
            patch.object(app_module, "_get_task", return_value=task),
            patch.object(app_module, "CONTENT_REPOSITORY", FakeRepository()),
        ):
            response = await app_module.api_task_results("live-preview")

        self.assertEqual(response["summary"]["captured_count"], 29)
        self.assertEqual(response["summary"]["record_count"], 30)
        self.assertEqual(response["summary"]["live"]["rooms"], 1)
        self.assertEqual(response["summary"]["live"]["products"], 0)
        self.assertEqual(response["summary"]["live"]["events"], 28)
        self.assertEqual(response["summary"]["live"]["event_types"], {"member": 28})


if __name__ == "__main__":
    unittest.main()
