import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import requests

from common.media_file import save_chunks, save_response
from social_media.bilibili import engine as bili
from social_media.bilibili.client import BilibiliClient
from social_media.douyin.comments import iter_comments
from social_media.douyin.crawler import select_best_video_source
from social_media.kuaishou import client as ks, engine as ks_engine
from social_media.tieba.client import BaiduTieBaClient
from social_media.zhihu import client as zh


class MediaTests(unittest.TestCase):
    def test_interruption_preserves_previous_file(self):
        def interrupted():
            yield b'partial'
            raise ConnectionError()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'video.mp4'
            path.write_bytes(b'old')
            with self.assertRaises(ConnectionError):
                save_chunks(path, interrupted())
            self.assertEqual(path.read_bytes(), b'old')
            self.assertEqual(list(path.parent.iterdir()), [path])

    def test_rejects_incomplete_or_error_response(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'video.mp4'
            for status, headers in [(200, {'Content-Length': '9'}), (200, {'Content-Type': 'text/html'}),
                                    (206, {'Content-Range': 'bytes 0-2/9'}),
                                    (206, {'Content-Range': 'bytes 0-2/3'})]:
                response = requests.Response()
                response.status_code = status
                response.headers.update(headers)
                response._content = b'abc'
                response._content_consumed = True
                if headers.get('Content-Range') == 'bytes 0-2/3':
                    self.assertEqual(save_response(response, path), 3)
                    self.assertEqual(path.read_bytes(), b'abc')
                else:
                    with self.assertRaises(ValueError):
                        save_response(response, path)
                    self.assertFalse(path.exists())

    def test_avoids_dash_video_only(self):
        variants = [{'format': fmt, 'play_addr': {'height': h, 'url_list': ['https://cdn/' + fmt]}}
                    for fmt, h in [('dash', 2160), ('mp4', 1080)]]
        self.assertEqual(select_best_video_source({'bit_rate': variants})[0], 'https://cdn/mp4')

    def test_comments_cycle_and_overlap(self):
        client = Mock()
        client.fetch_comment_page.side_effect = [
            dict(comments=[{'cid': 'a'}], has_more=True, cursor=2),
            dict(comments=[{'cid': 'a'}, {'cid': 'b'}], has_more=True, cursor=0)]
        rows = list(iter_comments(client, 'video', task_id='task', include_sub_comments=False,
                                  max_items=None, emit_log=Mock()))
        self.assertEqual(len(rows), 2)
        self.assertEqual(client.fetch_comment_page.call_count, 2)


class PagingTests(unittest.IsolatedAsyncioTestCase):
    async def test_bili_fixed_page_size(self):
        engine = bili.BilibiliCrawler()
        engine.client = Mock()
        engine._pause = AsyncMock()
        engine.client.search.side_effect = lambda keyword, page, page_size: {
            'result': [{'bvid': str(i)} for i in range((page-1)*page_size, page*page_size)]}
        with patch.object(bili, 'config', NS(CRAWLER_MAX_NOTES_COUNT=21, ENABLE_GET_COMMENTS=False)), \
             patch.object(bili.store, 'update_bilibili_video', AsyncMock(return_value=True)):
            await engine.search('test')
        self.assertEqual(engine.saved_content, 21)
        self.assertEqual([c.kwargs['page_size'] for c in engine.client.search.call_args_list], [20, 20])

    async def test_bili_replies_use_remaining_limit(self):
        client = object.__new__(BilibiliClient)
        client.get_video_comments = AsyncMock(return_value={
            'cursor': {'next': 0}, 'replies': [{'rpid': 1, 'rcount': 2}]})
        client.get_video_level_two_comments = AsyncMock(return_value={
            'replies': [{'rpid': 2}, {'rpid': 3}], 'page': {'count': 2}})
        result = await client.get_video_all_comments('video', 0, True, max_count=2)
        self.assertEqual([r['rpid'] for r in result], [1, 2])

    async def test_tieba_home_and_api_share_limit(self):
        client = object.__new__(BaiduTieBaClient)
        client._page_extractor = Mock()
        client._page_extractor.extract_tieba_thread_id_list_from_creator_page.return_value = ['1', '2']
        client.get_note_by_id = AsyncMock(side_effect=str)
        client.get_notes_by_creator = AsyncMock(return_value={
            'no': 0, 'data': {'thread_list': [{'thread_id': n} for n in [2, 3, 4]], 'has_more': 1}})
        result = await client.get_all_notes_by_creator_user_name(
            'author', 0, max_note_count=3, creator_page_html_content='html')
        self.assertEqual(result, ['1', '2', '3'])
        self.assertEqual(client.get_note_by_id.await_count, 3)

    async def test_tieba_overlapping_home_does_not_hide_later_page(self):
        client = object.__new__(BaiduTieBaClient)
        client._page_extractor = Mock()
        client._page_extractor.extract_tieba_thread_id_list_from_creator_page.return_value = ['1']
        client.get_note_by_id = AsyncMock(side_effect=str)
        client.get_notes_by_creator = AsyncMock(side_effect=[
            {'no': 0, 'data': {'thread_list': [{'thread_id': n}], 'has_more': 1}} for n in (1, 2)])
        result = await client.get_all_notes_by_creator_user_name(
            'author', 0, max_note_count=2, creator_page_html_content='html')
        self.assertEqual(result, ['1', '2'])

    async def test_kuaishou_error_does_not_retry_same_page(self):
        engine = object.__new__(ks_engine.KuaishouCrawler)
        engine.ks_client = NS(search_info_by_keyword=AsyncMock(side_effect=[{}, AssertionError()]))
        with patch.object(ks_engine, 'config', NS(CRAWLER_MAX_NOTES_COUNT=2, START_PAGE=1, KEYWORDS='k')):
            await engine.search()
        engine.ks_client.search_info_by_keyword.assert_awaited_once()

    async def test_kuaishou_creator_cursor_cycle(self):
        client = object.__new__(ks.KuaiShouClient)
        client.get_video_by_creater = AsyncMock(side_effect=[
            {'visionProfilePhotoList': {'feeds': [{'photo': {'id': key}}], 'pcursor': 'same'}}
            for key in ('a', 'b')])
        self.assertEqual(len(await client.get_all_videos_by_creator('author', 0)), 2)

    async def test_kuaishou_inline_replies_and_cursor(self):
        client = object.__new__(ks.KuaiShouClient)
        root = {'commentId': 'root', 'subComments': [{'commentId': 'a'}], 'subCommentsPcursor': 'next'}
        client.get_video_comments = AsyncMock(return_value={'visionCommentList': {'rootComments': [root]}})
        client.get_video_sub_comments = AsyncMock(return_value={'visionSubCommentList': {
            'subComments': [{'commentId': key} for key in ('a', 'b', 'c')]}})
        with patch.object(ks, 'config', NS(ENABLE_GET_SUB_COMMENTS=True)):
            result = await client.get_video_all_comments('id', 0, max_count=3)
        self.assertEqual([r['commentId'] for r in result], ['root', 'a', 'b'])
        client.get_video_sub_comments.assert_awaited_once_with('id', 'root', 'next')

    async def test_zhihu_reply_limit_before_callback(self):
        client = object.__new__(zh.ZhiHuClient)
        client._extractor = NS(extract_offset=lambda _: '', extract_comments=lambda _, data: data)
        client.get_child_comments = AsyncMock(return_value={'data': [1, 2, 3], 'paging': {}})
        callback = AsyncMock()
        with patch.object(zh, 'config', NS(ENABLE_GET_SUB_COMMENTS=True)):
            result = await client.get_comments_all_sub_comments(
                None, [NS(comment_id=1, sub_comment_count=3)], 0, callback, remaining=1)
        self.assertEqual(result, [1])
        callback.assert_awaited_once_with([1])

class DeliveryTests(unittest.TestCase):
    def test_index_only_changed_media(self):
        from core import indexing
        with tempfile.TemporaryDirectory() as folder, patch.object(indexing, 'OUTPUT_DIR', folder), \
             patch('core.content_repository.ContentRepository') as repo:
            root = Path(folder)
            (root / 'old.mp4').write_bytes(b'old')
            before = indexing.media_snapshot(root)
            (root / 'new.mp4').write_bytes(b'new')
            (root / 'empty.mp4').touch()
            (root / 'unfinished.mp4.part').write_bytes(b'partial')
            count = indexing.index_files('demo', folder, 'demo', 'task', 'kw', before=before)
            self.assertEqual(count, 1)
            record = repo.return_value.upsert_media.call_args.args[0]
            self.assertEqual(Path(record['local_path']).name, 'new.mp4')

    def test_output_ignores_fragments_and_other_jobs(self):
        from core.universal_downloader import UniversalDownloadService
        locate = UniversalDownloadService._locate_output_file
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            streams = [root / name for name in ('job_name.f137.mp4', 'job_name.f140.m4a',
                                                'job_name.mp4.part', 'job2_name.mp4', 'job_name.temp.mp4')]
            for stream in streams:
                stream.write_bytes(b'unfinished')
            self.assertIsNone(locate(root, 'job', list(map(str, streams))))
            final = root / 'job_name.mp4'
            final.write_bytes(b'merged')
            self.assertEqual(locate(root, 'job', list(map(str, streams))), final)

    def test_youtube_failure_does_not_publish_intermediate_file(self):
        from social_media.youtube import crawler
        def failed(cmd):
            Path(cmd[cmd.index('-o') + 1].replace('%(ext)s', 'mp4')).write_bytes(b'incomplete')
            return NS(returncode=1)
        with tempfile.TemporaryDirectory() as folder, patch.object(crawler, 'get_video_title', return_value='title'), \
             patch.object(crawler.subprocess, 'run', side_effect=failed):
            self.assertIsNone(crawler.download_and_mux_manually('https://youtu.be/12345678901', folder))
            self.assertEqual(list(Path(folder).iterdir()), [])
