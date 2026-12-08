"""Headless UI smoke test with a local mock X client (never calls X)."""
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import Mock

import uvicorn
from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from playwright.sync_api import sync_playwright

from core.app import STATIC_DIR, api_sources, page_twitter
from core.executor import PlatformExecutor
from core.twitter_publish import create_router
from common.paths import OUTPUT_ROOT


class TwitterPublishBrowserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        cls.executor = PlatformExecutor()
        router, cls.service = create_router(cls.executor)
        cls.service.directory = Path(cls.temp.name)
        app = FastAPI()
        app.include_router(router)
        app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
        app.get("/twitter")(page_twitter)
        app.get("/api/sources")(api_sources)

        @app.get("/api/tasks")
        def tasks(): return {"tasks": []}

        cls.sock = socket.socket()
        cls.sock.bind(("127.0.0.1", 0))
        cls.port = cls.sock.getsockname()[1]
        cls.server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        cls.thread = threading.Thread(target=lambda: cls.server.run(sockets=[cls.sock]), daemon=True)
        cls.thread.start()
        deadline = time.monotonic() + 5
        while not cls.server.started and time.monotonic() < deadline: time.sleep(.01)
        if not cls.server.started: raise RuntimeError("Local UI test server did not start")
        cls.playwright = sync_playwright().start()
        cls.browser = cls.playwright.chromium.launch(headless=True, executable_path=cls.playwright.chromium.executable_path)

    @classmethod
    def tearDownClass(cls):
        cls.browser.close(); cls.playwright.stop()
        cls.server.should_exit = True; cls.thread.join(timeout=5)
        cls.sock.close(); cls.executor.shutdown(wait=True); cls.temp.cleanup()

    def test_thread_post_reply_and_preview_invalidation(self):
        client = Mock()
        client.cookies = {"auth_token":"MOCK", "ct0":"MOCK"}
        client.viewer.return_value = {"id":"42", "handle":"demo", "name":"Demo"}
        client.create_post.side_effect = ["501", "502", "503", "504", "505", "506"]
        self.service.client_factory = lambda: client
        page = self.browser.new_page(viewport={"width":1440, "height":1000})
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.route("**/*", lambda route: route.continue_() if route.request.url.startswith(f"http://127.0.0.1:{self.port}/") else route.abort())
        page.goto(f"http://127.0.0.1:{self.port}/twitter")
        page.locator('#tab-publish-btn').wait_for(state="visible")
        page.locator('#tab-publish-btn').click()
        page.locator('#publishFile').set_input_files({"name":"draft.md", "mimeType":"text/markdown",
                                                    "buffer":"First line\nSecond line\n---\nSecond post\n---\nThird post".encode()})
        page.wait_for_function("document.getElementById('publishText').value.includes('Third post')")
        page.locator('#publishPreviewBtn').click()
        page.locator('#publishPreview').wait_for(state="visible")
        self.assertEqual(page.locator('#publishPreviewPosts article').count(), 3)
        self.assertIn('@demo', page.locator('#publishAccount').inner_text())
        self.assertTrue(page.locator('#publishStartBtn').is_disabled())
        self.assertEqual(client.create_post.call_count, 0)
        qa_dir = OUTPUT_ROOT / "qa"; qa_dir.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(qa_dir / "twitter-thread-desktop.png"), full_page=True)
        page.set_viewport_size({"width":390, "height":844})
        self.assertFalse(page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1"))
        page.screenshot(path=str(qa_dir / "twitter-thread-mobile.png"), full_page=True)
        page.set_viewport_size({"width":1440, "height":1000})
        page.locator('#publishConfirm').check()
        page.locator('#publishStartBtn').click()
        try:
            page.wait_for_function("document.getElementById('publishProgress').textContent.includes('完成 · 3/3')", timeout=12000)
        except Exception:
            self.fail(f"UI progress={page.locator('#publishProgress').inner_text()}, error={page.locator('#publishError').text_content()}, browser_errors={errors}, receipts={self.service.history()}")
        self.assertEqual([call.kwargs['reply_to'] for call in client.create_post.call_args_list], ['', '501', '502'])
        self.assertEqual(page.locator('#publishProgress a').count(), 3)

        for mode, text, target in (('post', 'A single post', ''), ('reply', 'A reply', 'https://x.com/demo/status/503')):
            page.locator(f'[data-publish-mode="{mode}"]').click()
            page.locator('#publishText').fill(text)
            if target: page.locator('#publishReplyTo').fill(target)
            page.locator('#publishPreviewBtn').click()
            page.locator('#publishPreview').wait_for(state="visible")
            if mode == 'post':
                page.locator('#publishConfirm').check()
                page.locator('#publishText').fill(text + ' changed')
                self.assertTrue(page.locator('#publishPreview').is_hidden())
                self.assertTrue(page.locator('#publishStartBtn').is_disabled())
                page.locator('#publishPreviewBtn').click()
                page.locator('#publishPreview').wait_for(state="visible")
            page.locator('#publishConfirm').check()
            page.locator('#publishStartBtn').click()
            page.wait_for_function("document.getElementById('publishPreview').hidden && !document.getElementById('publishText').disabled", timeout=10000)
        self.assertEqual(client.create_post.call_count, 5)
        self.assertEqual(client.create_post.call_args.kwargs['reply_to'], '503')
        # Simulate a lost HTTP response AFTER the server accepts the write. The
        # UI must poll the same token, never publish a second time.
        def lose_start_response(route):
            route.fetch()
            route.abort()
        page.route('**/api/twitter/publish/start', lose_start_response)
        page.locator('[data-publish-mode="post"]').click()
        page.locator('#publishText').fill('Accepted request with lost response')
        page.locator('#publishPreviewBtn').click()
        page.locator('#publishPreview').wait_for(state="visible")
        page.locator('#publishConfirm').check()
        page.locator('#publishStartBtn').click()
        page.wait_for_function("document.getElementById('publishPreview').hidden && !document.getElementById('publishText').disabled", timeout=10000)
        self.assertEqual(client.create_post.call_count, 6)
        self.assertEqual(len(self.service.history()), 4)
        self.assertFalse(errors, errors)
        page.close()


if __name__ == "__main__": unittest.main()
