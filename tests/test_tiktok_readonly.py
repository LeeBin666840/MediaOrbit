"""Offline tests: fake SDK responses, temporary repositories, no user sessions."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from core.base import CrawlerContext
from social_media.tiktok.adapter import TiktokCrawler
from social_media.tiktok.read_collector import ReadCollector, TikTokPartialError, read_options, unpack_page
from social_media.tiktok.readonly_api import TikTokReadClient, TikTokReadError, load_runtime, tiktok_url
from social_media.tiktok.readonly_worker import execute, permitted_url
from social_media.tiktok.export_api_session import build_runtime

VIDEO = 'https://www.tiktok.com/@demo/video/7554413908346408200'
VID = '7554413908346408200'


def context(**kw):
    values = dict(keyword=VIDEO, output_dir='', sink=None, emit_log=Mock(), max_items=5,
                  task_id='read-test', mode='detail', login_type='api_session', include_comments=True)
    values.update(kw)
    return CrawlerContext(**values)


def comment(cid, replies=0):
    return {'cid': cid, 'text': 'hello ' + cid, 'user': {'nickname': 'Alice'}, 'reply_comment_total': replies}


def post(pid):
    return {'id': pid, 'desc': 'A video', 'author': {'uniqueId': 'demo', 'secUid': 'sec'},
            'video': {'playAddr': 'https://cdn.example/video.mp4'}, 'stats': {'playCount': 3}}


class Repository:
    def __init__(self):
        self.content = []; self.comments = []; self.creators = []; self.media = []
    def upsert_content(self, row): self.content.append(row); return True
    def upsert_comment(self, row): self.comments.append(row); return True
    def upsert_creator(self, row): self.creators.append(row); return True
    def upsert_media(self, row): self.media.append(row); return True


class Client:
    root_referer = VIDEO
    def __init__(self, responses): self.responses = list(responses); self.calls = []
    def call(self, method, **kwargs):
        self.calls.append((method, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception): raise response
        return response


class ReadCollectorTests(unittest.TestCase):
    def test_api_cookie_collects_video_and_comments_together(self):
        runner, repo, client = self.run_fixture([post(VID),
            {'comments': [comment('1'), comment('2')], 'has_more': 0}],
            context(login_type='api_cookie'))
        self.assertEqual(runner.run(), 3)
        self.assertEqual(len(repo.content), 1)
        self.assertEqual(len(repo.media), 1)
        self.assertEqual(len(repo.comments), 2)
        self.assertEqual([call[0] for call in client.calls], ['get_video_detail', 'get_comments'])

    def test_api_cookie_empty_comments_still_saves_video(self):
        runner, repo, _ = self.run_fixture([post(VID), {'comments': [], 'has_more': 0}],
                                          context(login_type='api_cookie'))
        self.assertEqual(runner.run(), 1)
        self.assertEqual(len(repo.content), 1)

    def test_api_cookie_comment_failure_preserves_video_as_partial(self):
        runner, repo, _ = self.run_fixture([post(VID), TikTokReadError('empty')],
                                          context(login_type='api_cookie'))
        with self.assertRaises(TikTokPartialError) as error:
            runner.run()
        self.assertEqual(error.exception.saved_count, 1)
        self.assertEqual(len(repo.content), 1)

    def run_fixture(self, responses, ctx=None):
        repo, client = Repository(), Client(responses)
        collector = ReadCollector(ctx or context(), client=client, repository=repo, pause=Mock())
        return collector, repo, client

    def test_comment_pagination_dedup_exact_limit(self):
        runner, repo, client = self.run_fixture([
            {'comments': [comment('1'), comment('2')], 'has_more': 1, 'cursor': 9},
            {'comments': [comment('2'), comment('3'), comment('4')], 'has_more': 1, 'cursor': 18},
        ], context(max_items=3))
        self.assertEqual(runner.run(), 3)
        self.assertEqual([r['remote_id'] for r in repo.comments], ['1', '2', '3'])
        self.assertEqual(client.calls[1][1]['cursor'], '9')
        self.assertFalse(repo.content)

    def test_replies_share_total_budget_and_have_parent(self):
        runner, repo, client = self.run_fixture([
            {'comments': [comment('1', 4), comment('2')], 'has_more': 0},
            {'comments': [comment('r1'), comment('r2')], 'has_more': 1, 'cursor': 3},
            {'comments': [comment('r2'), comment('r3')], 'has_more': 0},
        ], context(max_items=4, include_sub_comments=True))
        self.assertEqual(runner.run(), 4)
        self.assertEqual([r['parent_remote_id'] for r in repo.comments], ['', '1', '1', '1'])
        self.assertEqual(client.calls[1][0], 'get_comment_replies')
        self.assertEqual(client.calls[1][1]['cursor'], '1')
        self.assertEqual(client.calls[1][1]['root_referer'], VIDEO)

    def test_replies_require_real_root_context_before_request(self):
        runner, repo, client = self.run_fixture([], context(include_sub_comments=True))
        client.root_referer = ''
        with self.assertRaisesRegex(TikTokReadError, 'root_referer'): runner.run()
        self.assertFalse(client.calls)

    def test_repeat_cursor_keeps_records_and_reports_partial(self):
        runner, repo, client = self.run_fixture([
            {'comments': [comment('1')], 'has_more': 1, 'cursor': 0},
        ])
        with self.assertRaises(TikTokPartialError) as error: runner.run()
        self.assertEqual(error.exception.saved_count, 1)
        self.assertEqual(len(client.calls), 1)

    def test_page_cap_is_partial_not_full_success(self):
        runner, repo, client = self.run_fixture([
            {'comments': [comment('1')], 'has_more': 1, 'cursor': 2},
        ], context(options={'max_pages': 1}))
        with self.assertRaisesRegex(TikTokPartialError, 'max_pages'): runner.run()
        self.assertEqual(len(repo.comments), 1)

    def test_empty_valid_vs_invalid_or_failed(self):
        runner, repo, _ = self.run_fixture([{'comments': [], 'has_more': 0}])
        self.assertEqual(runner.run(), 0)
        self.assertFalse(repo.content)
        for payload in ({}, {'comments': [], 'has_more': 1}, {'status_code': 10201},
                        {'comments': ['bad'], 'has_more': 0}):
            with self.subTest(payload=payload):
                runner, _, _ = self.run_fixture([payload])
                with self.assertRaises(TikTokReadError): runner.run()

    def test_midway_network_failure_partial(self):
        runner, repo, _ = self.run_fixture([
            {'comments': [comment('1')], 'has_more': 1, 'cursor': 1}, TikTokReadError('网络失败')])
        with self.assertRaises(TikTokPartialError): runner.run()
        self.assertEqual(len(repo.comments), 1)

    def test_author_posts_comments_media_and_dedup(self):
        runner, repo, client = self.run_fixture([
            {'userInfo': {'user': {'uniqueId': 'demo', 'secUid': 'sec'}, 'stats': {}}},
            {'itemList': [post(VID), post(VID)], 'hasMore': 1, 'cursor': 6},
            {'comments': [comment('c1')], 'has_more': 0},
            {'itemList': [post('7554413908346408201')], 'hasMore': 0},
            {'comments': [comment('c2')], 'has_more': 0},
        ], context(keyword='https://www.tiktok.com/@demo', mode='creator', max_items=2))
        self.assertEqual(runner.run(), 2)
        self.assertEqual(len(repo.content), 2)
        self.assertEqual(len(repo.media), 2)
        self.assertEqual(len(repo.comments), 2)
        self.assertEqual(client.calls[1][1]['sec_uid'], 'sec')
        self.assertEqual(client.calls[3][1]['cursor'], '6')

    def test_wrong_author_rejected(self):
        runner, repo, _ = self.run_fixture([
            {'userInfo': {'user': {'uniqueId': 'other', 'secUid': 'sec'}}}
        ], context(keyword='https://www.tiktok.com/@demo', mode='creator'))
        with self.assertRaises(TikTokReadError): runner.run()
        self.assertFalse(repo.content)

    def test_detail_only_reads_correct_video(self):
        runner, repo, client = self.run_fixture([post(VID)], context(include_comments=False))
        self.assertEqual(runner.run(), 1)
        self.assertEqual(client.calls[0][0], 'get_video_detail')
        self.assertEqual(repo.media[0]['remote_url'], 'https://cdn.example/video.mp4')

    def test_bad_options_and_external_url_rejected(self):
        for options in ({'page_size': 36}, {'max_pages': True}, {'max_replies': 0}):
            with self.assertRaises(ValueError): read_options(options)
        for url in ('https://evil.example/@demo', 'https://www.tiktok.com.evil/@demo',
                    'https://user@www.tiktok.com/@demo', 'http://www.tiktok.com/@demo'):
            with self.assertRaises(ValueError): tiktok_url(url)

    def test_api_adapter_does_not_touch_browser(self):
        ctx = context(dp=Mock())
        with patch('social_media.tiktok.read_collector.ReadCollector') as factory:
            factory.return_value.run.return_value = 3
            self.assertEqual(TiktokCrawler().run(ctx), 3)
        self.assertFalse(ctx.dp.mock_calls)


class BridgeTests(unittest.TestCase):
    def test_cookie_mode_uses_full_cookie_without_loading_runtime(self):
        cookies = {'s_v_web_id': 'fp', 'multi_sids': 'ids', 'sessionid': 'private', 'custom_context': 'context'}
        with patch('social_media.tiktok.auth.load_configured_cookies', return_value=(cookies, 'local')) as load, \
                patch.object(TikTokReadClient, '_verify_checkout'), \
                patch('social_media.tiktok.readonly_api.load_runtime', side_effect=AssertionError('runtime loaded')):
            client = TikTokReadClient(auth_mode='api_cookie')
        load.assert_called_once_with(preserve_all=True)
        self.assertEqual(set(client.runtime), {'cookie'})
        self.assertIn('custom_context=context', client.runtime['cookie'])

    def test_cookie_mode_rejects_missing_evidence_without_leaking_values(self):
        with patch('social_media.tiktok.auth.load_configured_cookies', return_value=({'sessionid': 'secret'}, 'local')):
            with self.assertRaises(TikTokReadError) as error:
                TikTokReadClient(auth_mode='api_cookie')
        self.assertNotIn('secret', str(error.exception))

    def test_pinned_sdk_read_contract_with_fake_transport(self):
        root = Path(__file__).resolve().parents[1]
        checkout = root / 'output/reference-tiktokapis-20261023'
        if not checkout.is_dir():
            self.skipTest('optional upstream checkout not installed')
        # Separate interpreter, no application imports; the HTTP method is
        # replaced before SDK execution, so no request can leave the machine.
        script = '''
import importlib.util,json,sys
from unittest.mock import patch
spec=importlib.util.spec_from_file_location('read_worker',sys.argv[1])
worker=importlib.util.module_from_spec(spec);spec.loader.exec_module(worker)
from curl_cffi import requests
class Response:
    status_code=200
    content=b'{"comments": [], "has_more": 0}'
    headers={}
    def raise_for_status(self): pass
    def json(self): return {"status_code":0,"comments":[],"has_more":0}
calls=[]
def fake(self,method,url,**kwargs):
    assert method=='GET'
    assert worker.permitted_url(url)
    assert kwargs['allow_redirects'] is False
    calls.append(method)
    return Response()
runtime={"cookie":"s_v_web_id=verify_test; msToken=test_token; sessionid=test_session",
 "document_cookie":"s_v_web_id=verify_test; msToken=test_token",
 "device_id":"7000000000000000001","odin_id":"7000000000000000002",
 "user_agent":"Mozilla/5.0 TestBrowser", "local_storage":{},"session_storage":{},"browser_metrics":{}}
with patch.object(requests.Session,'request',fake):
    result=worker.execute({"checkout":sys.argv[2],"runtime":runtime,"method":"get_comments",
        "kwargs":{"aweme_id":"7554413908346408200","referer":"https://www.tiktok.com/@demo/video/7554413908346408200"},
        "timeout":1,"proxy":"direct"})
print(json.dumps({"ok":result.get('ok'),"code":result.get('code'),"calls":len(calls)}))
'''
        result = subprocess.run([sys.executable, '-I', '-c', script,
                                 str(root / 'social_media/tiktok/readonly_worker.py'), str(checkout)],
                                capture_output=True, text=True, timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), {'ok': True, 'code': None, 'calls': 1})

    def test_worker_refuses_write_before_loading_sdk(self):
        self.assertEqual(execute({'method': 'post_comment'}), {'ok': False, 'code': 'blocked'})
        for url in ('https://evil.test/api/comment/list/', 'https://www.tiktok.com/api/comment/publish/',
                    'https://www.tiktok.com:8080/api/comment/list/', 'http://www.tiktok.com/@demo'):
            self.assertFalse(permitted_url(url))
        self.assertTrue(permitted_url('https://www.tiktok.com/api/comment/list/?cursor=0'))

    def test_runtime_validation_no_value_disclosure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'session.json'
            path.write_text('{"cookie":"secret-token"}', encoding='utf-8')
            with self.assertRaises(TikTokReadError) as err: load_runtime(path)
            self.assertNotIn('secret-token', str(err.exception))

    def test_child_errors_hidden_and_secrets_not_argv(self):
        client = TikTokReadClient.__new__(TikTokReadClient)
        client.runtime = {'cookie': 'sessionid=private-secret'}
        client.checkout = Path('fake-checkout'); client.timeout = 1
        response = subprocess.CompletedProcess([], 0, json.dumps({'ok': False, 'code': 'session'}), 'private-secret')
        with patch('social_media.tiktok.readonly_api.subprocess.run', return_value=response) as run:
            with self.assertRaises(TikTokReadError) as err: client.call('get_comments', aweme_id=VID)
        self.assertNotIn('private-secret', str(err.exception))
        self.assertNotIn('private-secret', str(run.call_args.args))
        self.assertIn('private-secret', run.call_args.kwargs['input'])

    def test_export_filters_other_domains_and_keeps_exact_state(self):
        capture = {'has_body': True, 'has_observed_request': True, 'cookie': 'visible=x',
                   'device_id': 'device', 'odin_id': 'odin', 'user_agent': 'Browser',
                   'local_storage': {}, 'session_storage': {}, 'browser_metrics': {},
                   'ms_token': 'token', 'root_referer': VIDEO}
        result = build_runtime(capture, [
            {'name': 'sessionid', 'value': 's', 'domain': '.tiktok.com'},
            {'name': 'other', 'value': 'foreign-secret', 'domain': '.other.example'},
        ])
        self.assertNotIn('foreign-secret', result['cookie'])
        self.assertEqual(result['device_id'], 'device')
        self.assertEqual(result['session_storage']['msToken'], 'token')
        capture['device_id'] = ''
        with self.assertRaises(TikTokReadError): build_runtime(capture, [])


class WebEntryTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_cookie_api_web_task(self):
        import core.app as app
        req = app.ScrapeRequest(platform='tiktok', mode='detail', inputs=[VIDEO], include_comments=True)
        captured = []
        with patch.object(app, '_set_task', side_effect=captured.append), \
                patch.object(app.PLATFORM_EXECUTOR, 'submit'):
            result = await app.start_task(req)
        self.assertEqual(result['code'], 200)
        self.assertEqual(captured[0].login_type, 'api_cookie')

    async def test_api_creator_comments_and_detail_without_comments(self):
        import core.app as app
        for mode, url, comments in [('creator', 'https://www.tiktok.com/@demo', True),
                                    ('detail', VIDEO, False)]:
            req = app.ScrapeRequest(platform='tiktok', mode=mode, inputs=[url],
                                    login_type='api_session', include_comments=comments,
                                    include_sub_comments=comments)
            captured = []
            with patch.object(app, '_set_task', side_effect=captured.append), \
                    patch.object(app.PLATFORM_EXECUTOR, 'submit') as submit:
                result = await app.start_task(req)
            self.assertEqual(result['code'], 200)
            self.assertEqual(captured[0].options['max_pages'], 20)
            submit.assert_called_once()

    async def test_invalid_api_options_and_browser_replies_rejected(self):
        import core.app as app
        for login, opts, replies in [('api_session', {'page_size': 0}, False),
                                     ('browser_profile', {}, True)]:
            req = app.ScrapeRequest(platform='tiktok', mode='detail', inputs=[VIDEO],
                                    login_type=login, include_comments=True,
                                    include_sub_comments=replies, options=opts)
            with patch.object(app.PLATFORM_EXECUTOR, 'submit') as submit:
                result = await app.start_task(req)
            self.assertEqual(result.status_code, 400)
            submit.assert_not_called()

    async def test_partial_web_task_keeps_count_and_never_starts_browser(self):
        import core.app as app
        from core.base import TaskInfo
        task = TaskInfo(task_id='read-web-test', platform='tiktok', keywords=[VIDEO],
                        mode='detail', login_type='api_session', include_comments=True)
        crawler = Mock()
        crawler.requires_browser.return_value = True
        crawler.run.side_effect = TikTokPartialError(3, '分页中断')
        with patch.object(app, '_get_task', return_value=task), \
                patch.object(app, '_set_task'), patch.object(app, 'get_crawler', return_value=crawler), \
                patch.object(app, 'get_browser') as browser, \
                patch.object(app, 'emit_log'), patch.object(app, 'emit_status'):
            app.batch_runner(task.task_id)
        self.assertEqual(task.status, 'partial')
        self.assertEqual(task.counts[VIDEO], 3)
        browser.assert_not_called()


if __name__ == '__main__':
    unittest.main()
