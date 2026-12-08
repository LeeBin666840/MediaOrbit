"""No live X calls or real credentials: exercise writes only with mock clients."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.twitter_publish import create_router
from social_media.twitter.publishing import (
    PublicationService, PublishRejected, PublishUncertain, XPublishClient,
    parse_reply_target, tweet_weight, validate_draft,
)


ACCOUNT = {"id": "42", "handle": "demo", "name": "Demo"}


def fake_client(ids=("101", "102", "103")):
    client = Mock()
    client.cookies = {"auth_token": "FAKE_TOKEN", "ct0": "FAKE_CSRF"}
    client.viewer.return_value = dict(ACCOUNT)
    client.create_post.side_effect = list(ids)
    return client


class DraftTests(unittest.TestCase):
    def test_split_preserves_lines_and_normalizes_windows_newline(self):
        draft = validate_draft("thread", "one\r\nsecond line\r\n---\r\ntwo")
        self.assertEqual(draft["posts"], ["one\nsecond line", "two"])

    def test_empty_segments_and_wrong_count_are_rejected(self):
        for text in ("one", "---\none\n---\ntwo", "one\n---\n---\ntwo", "one\n---\ntwo\n---"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_draft("thread", text)
        with self.assertRaises(ValueError):
            validate_draft("thread", "\n---\n".join(["one"] * 26))

    def test_weights_cjk_urls_and_emoji(self):
        for text, expected in (("abc", 3), ("中文", 4), ("https://example.com/a", 23),
                               ("👨‍👩‍👧‍👦", 2), ("🇺🇸", 2), ("👍🏽", 2), ("1️⃣", 2), ("e\u0301", 1)):
            with self.subTest(text=text):
                self.assertEqual(tweet_weight(text), expected)
        self.assertEqual(tweet_weight("https://example.com/a。好"), 27)

    def test_long_requires_explicit_opt_in(self):
        with self.assertRaisesRegex(ValueError, "超过 280"):
            validate_draft("post", "字" * 141)
        self.assertEqual(validate_draft("post", "字" * 141, allow_long=True)["weights"], [282])

    def test_reply_target_validated_without_auto_mode_conversion(self):
        self.assertEqual(parse_reply_target("https://x.com/demo/status/123?s=20"), "123")
        self.assertEqual(parse_reply_target("https://x.com/i/status/123"), "123")
        for bad in ("https://evilx.com/demo/status/123", "https://x.com/demo", "abc", "https://x.com.evil/demo/status/123"):
            with self.assertRaises(ValueError): parse_reply_target(bad)
        with self.assertRaises(ValueError): validate_draft("reply", "hi")
        with self.assertRaises(ValueError): validate_draft("post", "hi", reply_to="123")
        self.assertEqual(validate_draft("reply", "hi", reply_to="123")["reply_to"], "123")

    def test_single_post_does_not_split_delimiters(self):
        self.assertEqual(validate_draft("post", "a\n---\nb")["posts"], ["a\n---\nb"])
        for seconds in (0, 1, 61, float("nan"), float("inf")):
            with self.assertRaises(ValueError): validate_draft("post", "a", interval=seconds)


class MutationTests(unittest.TestCase):
    def setUp(self):
        self.client = XPublishClient("auth_token=FAKE; ct0=FAKE", "")
        self.real_session = self.client.session
        self.client.session = Mock()
        self.client._headers = Mock(return_value={"x-client-transaction-id": "FAKE"})
        self.client._operation = Mock(return_value=("query-id", {"test": True}))

    def tearDown(self): self.real_session.close()

    def test_create_body_and_reply_chain_parameters(self):
        self.client.session.post.return_value = Mock(status_code=200)
        self.client.session.post.return_value.json.return_value = {"data": {"create_tweet": {"tweet_results": {"result": {"rest_id": "123"}}}}}
        self.assertEqual(self.client.create_post("Hello", reply_to="100"), "123")
        body = self.client.session.post.call_args.kwargs["json"]
        self.assertEqual(body["queryId"], "query-id")
        self.assertEqual(body["variables"]["reply"]["in_reply_to_tweet_id"], "100")
        self.assertEqual(body["variables"]["tweet_text"], "Hello")
        self.assertNotIn("fieldToggles", body)

    def test_long_post_operation_and_id(self):
        response = Mock(status_code=200)
        response.json.return_value = {"data": {"notetweet_create": {"tweet_results": {"result": {"rest_id": "456"}}}}}
        self.client.session.post.return_value = response
        self.assertEqual(self.client.create_post("字" * 141, long=True), "456")
        self.client._operation.assert_called_once_with("CreateNoteTweet")

    def test_timeout_is_uncertain_and_never_retried(self):
        self.client.session.post.side_effect = TimeoutError("sensitive response must not leak")
        with self.assertRaises(PublishUncertain) as caught: self.client.create_post("hi")
        self.assertNotIn("sensitive", str(caught.exception))
        self.client.session.post.assert_called_once()

    def test_404_no_refresh_no_resend(self):
        self.client.session.post.return_value = Mock(status_code=404)
        with patch.object(self.client, "refresh_operations") as refresh:
            with self.assertRaises(PublishRejected): self.client.create_post("hi")
            refresh.assert_not_called()
            self.client.session.post.assert_called_once()

    def test_missing_id_and_partial_graphql_errors_are_uncertain(self):
        for payload in ({}, {"data": {"create_tweet": None}, "errors": [{"code": 1}]}):
            self.client.session.post.return_value = Mock(status_code=200)
            self.client.session.post.return_value.json.return_value = payload
            with self.assertRaises(PublishUncertain): self.client.create_post("hi")

    def test_explicit_graphql_rejection_and_guest_block(self):
        self.client.session.post.return_value = Mock(status_code=200)
        self.client.session.post.return_value.json.return_value = {"errors": [{"code": 186, "message": "private text"}]}
        with self.assertRaises(PublishRejected) as caught: self.client.create_post("hi")
        self.assertNotIn("private text", str(caught.exception))
        self.client.cookies.pop("auth_token")
        self.client.session.post.reset_mock()
        with self.assertRaises(PublishRejected): self.client.create_post("hi")
        self.client.session.post.assert_not_called()

    def test_viewer_parses_current_core_and_legacy(self):
        for user in ({"rest_id":"42", "core":{"screen_name":"demo", "name":"Demo"}},
                     {"rest_id":"42", "legacy":{"screen_name":"demo", "name":"Demo"}}):
            with patch.object(self.client, "_request", return_value={"data":{"viewer":{"user_results":{"result":user}}}}):
                self.assertEqual(self.client.viewer(), ACCOUNT)

    def test_viewer_registry_refresh_preserves_mutation_id(self):
        self.client._registry = {"operations":{"CreateTweet":{"queryId":"fresh-write-id", "featureSwitches":[]}}}
        shell = Mock(status_code=200, text="mock shell")
        self.client.session.get.return_value = shell
        script = Mock(status_code=200, text='queryId:"fresh-viewer-id",operationName:"Viewer",operationType:"query",metadata:{featureSwitches:[],fieldToggles:[]}')
        with tempfile.TemporaryDirectory() as directory, \
             patch("social_media.twitter.x_client._REGISTRY_CACHE", Path(directory)/"registry.json"), \
             patch("social_media.twitter.x_client._asset_urls", return_value=["https://abs.twimg.com/mock.js"]), \
             patch("social_media.twitter.x_client.requests.get", return_value=script):
            self.client.refresh_operations(required_operations={"Viewer"})
        self.assertEqual(XPublishClient._operation(self.client, "Viewer")[0], "fresh-viewer-id")
        self.assertEqual(XPublishClient._operation(self.client, "CreateTweet")[0], "fresh-write-id")


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.queue = []
        self.client = fake_client()
        self.service = PublicationService(lambda f,*a: self.queue.append((f,a)), Path(self.temp.name), lambda:self.client)

    def tearDown(self): self.temp.cleanup()

    def prepare(self, text="a\n---\nb\n---\nc", reply_to=""):
        return self.service.prepare(validate_draft("thread", text, reply_to=reply_to))

    def run_queued(self):
        f, args = self.queue.pop(0)
        with patch("social_media.twitter.publishing.time.sleep"): f(*args)

    def test_preview_no_mutation_and_expired_preview_no_submission(self):
        preview = self.prepare()
        self.client.create_post.assert_not_called()
        self.client.refresh_operations.assert_called_once_with(required_operations={"CreateTweet"})
        self.service._drafts[preview["token"]]["expires"] = 0
        with self.assertRaises(ValueError):
            self.service.start(preview["token"], confirmed=True, expected_account="42")
        self.assertFalse(self.queue)

    def test_confirmation_and_account_required(self):
        preview = self.prepare()
        for confirm, account in ((False,"42"),(True,"43")):
            with self.assertRaises(ValueError): self.service.start(preview["token"], confirmed=confirm, expected_account=account)
        self.client.create_post.assert_not_called()

    def test_thread_follows_previous_post_and_double_submission_is_idempotent(self):
        preview = self.prepare(reply_to="99")
        token = preview["token"]
        first = self.service.start(token, confirmed=True, expected_account="42")
        self.assertEqual(first["status"], "queued")
        self.service.start(token, confirmed=True, expected_account="42")
        self.assertEqual(len(self.queue), 1)
        self.run_queued()
        self.assertEqual([c.kwargs["reply_to"] for c in self.client.create_post.call_args_list], ["99","101","102"])
        self.assertEqual(self.service.get(token)["status"], "completed")
        self.service.start(token, confirmed=True, expected_account="42")
        self.assertEqual(len(self.queue), 0)

    def test_failure_keeps_links_and_stops_remaining_posts(self):
        self.client.create_post.side_effect = ["101", PublishRejected("rejected"), "103"]
        preview = self.prepare()
        self.service.start(preview["token"], confirmed=True, expected_account="42")
        self.run_queued()
        receipt = self.service.get(preview["token"])
        self.assertEqual(receipt["status"], "partial")
        self.assertEqual(receipt["failed_index"], 2)
        self.assertEqual(len(receipt["published"]), 1)
        self.assertEqual(self.client.create_post.call_count, 2)

    def test_timeout_and_restart_never_resume(self):
        self.client.create_post.side_effect = ["101", PublishUncertain("unknown")]
        preview = self.prepare()
        self.service.start(preview["token"], confirmed=True, expected_account="42")
        self.run_queued()
        self.assertEqual(self.service.get(preview["token"])["status"], "uncertain")
        second = self.prepare()
        self.service.start(second["token"], confirmed=True, expected_account="42")
        restarted = PublicationService(Mock(), Path(self.temp.name), lambda:self.client)
        self.assertEqual(restarted.get(second["token"])["status"], "uncertain")
        restarted.start(second["token"], confirmed=True, expected_account="42")
        restarted.submit.assert_not_called()

    def test_changed_cookie_or_changed_account_blocks_publication(self):
        for changed_cookie in (True, False):
            self.client = fake_client()
            preview = self.prepare()
            self.service.start(preview["token"], confirmed=True, expected_account="42")
            if changed_cookie: self.client.cookies["auth_token"] = "different"
            else: self.client.viewer.return_value = {**ACCOUNT, "id":"43"}
            self.run_queued()
            self.assertEqual(self.service.get(preview["token"])["status"], "failed")
            self.client.create_post.assert_not_called()

    def test_receipts_have_no_body_or_cookie(self):
        preview = self.prepare("SECRET_BODY\n---\nSECOND_SECRET")
        self.service.start(preview["token"], confirmed=True, expected_account="42")
        self.run_queued()
        text = self.service._path(preview["token"]).read_text(encoding="utf-8")
        for private in ("SECRET_BODY", "SECOND_SECRET", "FAKE_TOKEN", "FAKE_CSRF", "auth_token"):
            self.assertNotIn(private, text)
        self.assertEqual(len(json.loads(text)["text_sha256"]), 64)
        self.assertFalse(self.service._drafts)

    def test_single_post_reply_and_long_dispatch(self):
        for mode, target, text, allow_long in (("post","","hello",False), ("reply","98","hi",False), ("post","","字"*141,True)):
            client = fake_client(("200",))
            self.client = client
            preview = self.service.prepare(validate_draft(mode, text, target, allow_long=allow_long))
            self.service.start(preview["token"], confirmed=True, expected_account="42")
            self.run_queued()
            client.create_post.assert_called_once_with(text, reply_to=target, long=allow_long)

    def test_enqueue_failure_never_sends(self):
        preview = self.prepare()
        self.service.submit = Mock(side_effect=RuntimeError())
        with self.assertRaises(ValueError): self.service.start(preview["token"], confirmed=True, expected_account="42")
        self.client.create_post.assert_not_called()
        self.assertEqual(self.service.get(preview["token"])["status"], "failed")


class PublishApiTests(unittest.TestCase):
    def setUp(self):
        router, self.service = create_router(Mock())
        app = FastAPI(); app.include_router(router)
        self.client = TestClient(app)
        self.origin = {"Origin":"http://testserver"}

    def test_preview_route_returns_actual_account_without_publishing(self):
        with patch.object(self.service, "prepare", return_value={"account":ACCOUNT, "token":"a"*32}) as prepare:
            response = self.client.post("/api/twitter/publish/preview", headers=self.origin, json={"mode":"thread", "text":"a\n---\nb"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["account"]["handle"], "demo")
        self.assertEqual(prepare.call_args.args[0]["posts"], ["a","b"])

    def test_cross_origin_missing_origin_and_false_confirmation(self):
        for origin in ({}, {"Origin":"https://evil.example"}):
            response = self.client.post("/api/twitter/publish/preview", headers=origin, json={"text":"a\n---\nb"})
            self.assertEqual(response.status_code, 403)
        response = self.client.post("/api/twitter/publish/start", headers=self.origin,
                                    json={"token":"a"*32,"expected_account":"42","confirmed":False})
        self.assertEqual(response.status_code, 400)

    def test_invalid_body_blocks_prepare_and_no_sensitive_error_echo(self):
        with patch.object(self.service, "prepare") as prepare:
            response = self.client.post("/api/twitter/publish/preview", headers=self.origin, json={"text":"one"})
            self.assertEqual(response.status_code, 400)
            prepare.assert_not_called()
        with patch.object(self.service, "prepare", side_effect=RuntimeError("FAKE_TOKEN")):
            response = self.client.post("/api/twitter/publish/preview", headers=self.origin, json={"text":"a\n---\nb"})
        self.assertEqual(response.status_code, 502)
        self.assertNotIn("FAKE_TOKEN", response.text)

    def test_payload_rejects_credentials_and_confirmation_string(self):
        response = self.client.post("/api/twitter/publish/preview", headers=self.origin,
                                    json={"text":"a\n---\nb","cookie":"FAKE"})
        self.assertEqual(response.status_code, 422)
        response = self.client.post("/api/twitter/publish/start", headers=self.origin,
                                    json={"token":"a"*32,"expected_account":"42","confirmed":"true"})
        self.assertEqual(response.status_code, 422)

    def test_invalid_receipt_paths_blocked(self):
        self.assertEqual(self.client.get("/api/twitter/publish/not-a-token").status_code, 404)

    def test_real_workspace_has_independent_publish_tab(self):
        from core.app import app
        with TestClient(app) as client:
            page = client.get("/twitter")
            for value in ('data-tab="publish"', 'id="publishText"', 'id="publishPreviewBtn"', '/static/twitter_publish.js'):
                self.assertIn(value, page.text)
            self.assertNotIn('id="publishText"', client.get("/douyin").text)


if __name__ == "__main__": unittest.main()
