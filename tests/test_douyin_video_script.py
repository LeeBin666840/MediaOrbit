import hashlib
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

SCRIPT_DIR = Path(__file__).resolve().parents[1] / 'a_bogus'
sys.path.insert(0, str(SCRIPT_DIR))
spec = importlib.util.spec_from_file_location('douyin_video_script', SCRIPT_DIR / 'video.py')
video = importlib.util.module_from_spec(spec)
spec.loader.exec_module(video)
sys.path.remove(str(SCRIPT_DIR))
VIDEO_ID = '7717726234850888987'


class DouyinVideoScriptTests(unittest.TestCase):
    def test_signature_rejection_falls_back_to_sdk(self):
        detail = {'aweme_id': VIDEO_ID}
        with patch.object(video, 'load_cookies', return_value={'UIFID': 'private'}), \
             patch.object(video, 'fetch_api_detail', side_effect=ValueError('Signature Not Found')), \
             patch.object(video, 'fetch_browser_detail', return_value=detail) as browser:
            self.assertEqual(video.fetch_video_detail(VIDEO_ID), detail)
            browser.assert_called_once_with(VIDEO_ID, {'UIFID': 'private'})

    def test_missing_cookie_can_fetch_public_video(self):
        with patch.object(video, 'load_cookies', side_effect=FileNotFoundError), \
             patch.object(video, 'fetch_api_detail') as api, \
             patch.object(video, 'fetch_browser_detail', return_value={'aweme_id': VIDEO_ID}):
            self.assertEqual(video.fetch_video_detail(VIDEO_ID)['aweme_id'], VIDEO_ID)
            api.assert_not_called()

    def test_api_error_preserves_reason_without_printing_signed_url(self):
        response = Mock(status_code=403, text='Blocked by ArgusSecurityPlugin Signature Not Found')
        with patch.object(video, 'build_signed_url', return_value='https://www.douyin.com/?secret=token'), \
             patch.object(video.requests, 'get', return_value=response) as get:
            with self.assertRaisesRegex(ValueError, 'HTTP 403，Signature Not Found') as error:
                video.fetch_api_detail(VIDEO_ID, {'UIFID': 'private'})
            self.assertNotIn('token', str(error.exception))
            self.assertEqual(get.call_args.kwargs['headers']['uifid'], 'private')
            response.json.assert_not_called()

    def test_rejects_missing_or_different_video(self):
        for data in ({'status_code': 0}, {'status_code': 0, 'aweme_detail': {'aweme_id': '123'}}):
            with self.assertRaisesRegex(ValueError, '目标作品'):
                video.validate_detail(data, VIDEO_ID)

    def test_selects_highest_resolution_mp4_and_skips_dash(self):
        variants = [
            {'format': 'mp4', 'bit_rate': 2000, 'play_addr': {
                'width': 1920, 'height': 1080, 'url_list': ['https://cdn/1080']}},
            {'format': 'mp4', 'bit_rate': 1000, 'play_addr': {
                'width': 3640, 'height': 2048, 'url_list': ['https://cdn/best']}},
            {'format': 'dash', 'bit_rate': 3000, 'play_addr': {
                'width': 3840, 'height': 2160, 'url_list': ['https://cdn/dash']}},
        ]
        self.assertEqual(video.select_video_address({'bit_rate': variants})['url_list'], ['https://cdn/best'])

    def test_bad_mirror_retries_and_only_saves_verified_video(self):
        payload = b'example mp4 content'
        detail = {'aweme_id': VIDEO_ID, 'desc': 'test', 'video': {'play_addr': {
            'url_list': ['https://cdn/bad', 'https://cdn/good'], 'data_size': len(payload),
            'file_hash': hashlib.md5(payload).hexdigest()}}}
        def response_for(data):
            response = Mock()
            response.__enter__ = Mock(return_value=response)
            response.__exit__ = Mock(return_value=False)
            response.headers = {'Content-Type': 'video/mp4', 'Content-Length': str(len(data))}
            response.iter_content.return_value = iter([data])
            return response
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(video, 'fetch_video_detail', return_value=detail), \
             patch.object(video.requests, 'get', side_effect=[response_for(b'x'), response_for(payload)]):
            target = video.download_video('https://www.douyin.com/video/' + VIDEO_ID, folder)
            self.assertEqual(target.read_bytes(), payload)
            self.assertFalse(list(Path(folder).glob('*.part')))

    def test_bad_checksum_never_creates_final_file(self):
        payload = b'wrong data'
        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.headers = {'Content-Type': 'video/mp4', 'Content-Length': str(len(payload))}
        response.iter_content.return_value = iter([payload])
        detail = {'aweme_id': VIDEO_ID, 'video': {'play_addr': {
            'url_list': ['https://cdn/bad'], 'file_hash': '0' * 32}}}
        with tempfile.TemporaryDirectory() as folder, \
             patch.object(video, 'fetch_video_detail', return_value=detail), \
             patch.object(video.requests, 'get', return_value=response):
            with self.assertRaisesRegex(ValueError, 'MD5'):
                video.download_video('https://www.douyin.com/video/' + VIDEO_ID, folder)
            self.assertEqual(list(Path(folder).iterdir()), [])


if __name__ == '__main__':
    unittest.main()
