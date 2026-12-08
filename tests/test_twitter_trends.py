"""Offline tests: snapshots, safe cURL parsing and local HTTP endpoints."""
import csv
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from urllib.parse import urlencode

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.twitter_trends import create_router
from social_media.twitter.trend_regions import PRIORITY_REGIONS, SUPPORTED_REGIONS, region_options
from social_media.twitter.trends import (
    TrendsService, TrendsError, TrendsBusy, XTrendsClient,
    parse_curl, parse_trends, import_curl, public_snapshot, snapshot_csv,
    parse_regions, parse_place_trends,
)


def row(name="Topic", rank="1", promoted=False, count=None):
    result = {"itemType":"TimelineTrend", "name":name, "rank":rank,
              "trend_metadata":{"domain_context":"Sports · Trending"},
              "trend_url":{"url":"twitter://search/?query=%22Topic%22"},
              "grouped_trends":[{"name":"Related"}]}
    if promoted: result['promoted_metadata'] = {"advertiser_id":"42"}
    if count is not None: result['trend_metadata']['tweet_count'] = count
    return result


def payload(rows=None, cursor="", terminate=False):
    content = rows if rows is not None else [row()]
    nodes = [{"content":{"itemContent":value}} for value in content]
    if cursor: nodes.append({"content":{"cursorType":"Bottom", "value":cursor}})
    instructions = [{"type":"TimelineAddEntries", "entries":nodes}]
    if terminate: instructions.append({"type":"TimelineTerminateTimeline", "direction":"Bottom"})
    return {"data":{"timeline":{"instructions":instructions}}}


def curl_fixture():
    query = urlencode({"variables":json.dumps({"timelineId":"timeline", "cursor":"OLD"}),
                       "features":json.dumps({"feature":True})})
    return f"curl --url 'https://x.com/i/api/graphql/id/GenericTimelineById?{query}' -b 'auth_token=TEST; ct0=TEST' -H 'Authorization: OLD_SECRET' -H 'x-client-transaction-id: OLD_SIGN'"


REGIONS = [{"code":"JP", "name":"Japan", "woeid":23424856},
           {"code":"US", "name":"United States", "woeid":23424977}]


def place_payload(woeid=23424856, name='日本の話題'):
    return [{"locations":[{"name":"Japan" if woeid == 23424856 else "United States", "woeid":woeid}],
             "as_of":"2026-10-10T10:00:00Z", "created_at":"2026-10-10T09:58:00Z",
             "trends":[{"name":name, "url":"http://twitter.com/search?q=%23Japan", "tweet_volume":None, "promoted_content":None},
                       {"name":"Second", "url":"http://twitter.com/search?q=Second", "tweet_volume":0, "promoted_content":None}]}]


class TrendsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.directory = Path(self.temp.name)
        self.client = Mock()
        self.client.trends.return_value = payload(terminate=True)
        self.service = TrendsService(self.directory, lambda:self.client)

    def tearDown(self): self.temp.cleanup()

    def test_curl_discards_transient_secrets_and_cursor(self):
        profile, cookie = parse_curl(curl_fixture())
        self.assertEqual(cookie, 'auth_token=TEST; ct0=TEST')
        self.assertEqual(profile['query_id'], 'id')
        self.assertEqual(profile['timeline_id'], 'timeline')
        self.assertNotIn('OLD', json.dumps(profile))

    def test_curl_rejects_other_domains_mutations_and_missing_auth(self):
        for bad in (curl_fixture().replace('https://x.com/', 'https://evil.com/'),
                    curl_fixture() + ' -X POST', curl_fixture() + " -d '{}'",
                    curl_fixture().replace('auth_token=TEST;', ''), curl_fixture() + ' -X'):
            with self.subTest(bad=bad[:20]), self.assertRaises(ValueError): parse_curl(bad)

    def test_import_never_overwrites(self):
        path = self.directory / 'curl.txt'; path.write_text(curl_fixture(), encoding='utf-8')
        destination = self.directory / 'config'
        result = import_curl(path, destination)
        self.assertFalse(result['cursor_saved'])
        self.assertNotIn('OLD_SECRET', (destination/'request.json').read_text())
        with self.assertRaises(ValueError): import_curl(path, destination)

    def test_parse_rank_promotions_counts_deep_links(self):
        source = payload([row(count=0), row('Ad', '', True), row('No count', '2')], 'NEXT', True)
        result = parse_trends(source)
        self.assertEqual(len(result['trends']), 2)
        self.assertEqual(result['trends'][0]['rank'], 1)
        self.assertEqual(result['trends'][0]['post_count'], 0)
        self.assertIsNone(result['trends'][1]['post_count'])
        self.assertEqual(len(result['promoted']), 1)
        self.assertIsNone(result['promoted'][0]['rank'])
        self.assertEqual(result['trends'][0]['search_url'], 'https://x.com/search?q=%22Topic%22&src=trend_click')
        self.assertEqual(result['cursor'], 'NEXT')
        self.assertTrue(result['terminated'])

    def test_display_count_never_becomes_exact_and_country_only_hint(self):
        entry = row()
        entry['trend_metadata'].update(meta_description='12.3K posts', domain_context='Trending in United States')
        result = parse_trends(payload([entry]))
        self.assertIsNone(result['trends'][0]['post_count'])
        self.assertEqual(result['trends'][0]['post_count_display'], '12.3K posts')
        self.assertEqual(result['region_hints'], ['United States'])

    def test_client_starts_without_old_cursor(self):
        client = XTrendsClient('auth_token=TEST; ct0=TEST', profile={'timeline_id':'test'})
        try:
            with patch.object(client, '_request') as request:
                client.trends(); client.trends('NEXT')
                self.assertNotIn('cursor', request.call_args_list[0].args[1])
                self.assertEqual(request.call_args_list[1].args[1]['cursor'], 'NEXT')
        finally: client.close()

    def test_client_requires_login(self):
        client = XTrendsClient()
        try:
            with self.assertRaises(TrendsError): client.trends()
        finally: client.close()

    def test_terminator_stops_paging_and_private_raw_not_exported(self):
        self.client.trends.return_value = payload(cursor='STALE', terminate=True)
        result = self.service.refresh('US manually set')
        self.client.trends.assert_called_once_with('')
        self.assertTrue(result['complete'])
        self.assertFalse(result['region_verified'])
        stored = self.service.latest()
        self.assertIn('raw_pages', stored)
        self.assertNotIn('raw_pages', public_snapshot(stored))
        self.assertEqual(self.service.get(result['id']), stored)
        self.client.close.assert_called_once()

    @patch('social_media.twitter.trends.time.sleep')
    def test_paging_dedup_and_partial_failure(self, sleep):
        self.client.trends.side_effect = [payload(cursor='NEXT'), payload([row(), row('Two', '2')], 'LAST'), RuntimeError('SECRET')]
        result = self.service.refresh()
        self.assertEqual([call.args[0] for call in self.client.trends.call_args_list], ['', 'NEXT', 'LAST'])
        self.assertEqual(len(result['trends']), 2)
        self.assertFalse(result['complete'])
        self.assertIn('后续页', result['warning'])
        self.assertNotIn('SECRET', json.dumps(result))

    @patch('social_media.twitter.trends.time.sleep')
    def test_duplicate_cursor_and_page_cap(self, sleep):
        self.client.trends.return_value = payload(cursor='NEXT')
        result = self.service.refresh()
        self.assertEqual(self.client.trends.call_count, 2)
        self.assertIn('重复', result['warning'])
        self.service._last_request = 0
        result = self.service.refresh(max_pages=1)
        self.assertIn('上限', result['warning'])

    def test_empty_response_preserves_old_snapshot(self):
        self.service.refresh()
        self.service._last_request = 0
        before = self.service.latest()
        self.client.trends.return_value = payload([])
        with self.assertRaises(TrendsError): self.service.refresh()
        self.assertEqual(self.service.latest(), before)

    def test_throttle_and_lock(self):
        self.service.refresh()
        with self.assertRaises(TrendsBusy): self.service.refresh()
        self.service._lock.acquire()
        try:
            with self.assertRaises(TrendsBusy): self.service.refresh()
        finally: self.service._lock.release()

    def test_close_failure_does_not_leak_lock(self):
        self.client.close.side_effect = RuntimeError('Close failed')
        with self.assertRaises(RuntimeError): self.service.refresh()
        self.assertFalse(self.service._lock.locked())

    def test_csv_preserves_empty_counts_and_blocks_formulas(self):
        self.client.trends.return_value = payload([row('=FORMULA()')], terminate=True)
        text = snapshot_csv(self.service.refresh())
        cells = list(csv.reader(io.StringIO(text.lstrip('\ufeff'))))
        self.assertEqual(cells[1][1], "'=FORMULA()")
        self.assertEqual(cells[1][3], '')

    def test_snapshot_id_traversal_rejected(self):
        with self.assertRaises(ValueError): self.service.get('../cookie')

    def test_available_regions_excludes_city_and_validates_country_code(self):
        result = parse_regions([
            {'woeid':1, 'name':'Worldwide'},
            {'woeid':23424856, 'name':'Japan', 'countryCode':'JP', 'placeType':{'name':'Country'}},
            {'woeid':1118370, 'name':'Tokyo', 'countryCode':'JP', 'placeType':{'name':'Town'}},
            {'woeid':123, 'name':'Bad', 'countryCode':'JAPAN', 'placeType':{'name':'Country'}},
        ])
        self.assertEqual([item['code'] for item in result], ['WORLD', 'JP'])
        self.assertEqual(result[1]['woeid'], 23424856)

    def test_place_parser_requires_matching_location_and_separates_ads(self):
        source = place_payload()
        source[0]['trends'].append({'name':'Ad', 'tweet_volume':20, 'promoted_content':{'id':'ad'}})
        result = parse_place_trends(source, REGIONS[0])
        self.assertEqual([r['rank'] for r in result['trends']], [1,2])
        self.assertIsNone(result['trends'][0]['post_count'])
        self.assertEqual(result['trends'][1]['post_count'], 0)
        self.assertIsNone(result['promoted'][0]['rank'])
        self.assertEqual(result['trends'][0]['search_url'], 'https://x.com/search?q=%23Japan&src=trend_click')
        with self.assertRaises(TrendsError): parse_place_trends(source, REGIONS[1])
        with self.assertRaises(TrendsError): parse_place_trends([], REGIONS[0])

    def test_refresh_jp_us_uses_different_woeids_and_region_snapshots(self):
        self.client.available_regions.return_value = REGIONS
        self.client.place_trends.side_effect = lambda w:place_payload(w, '日本の話題' if w==23424856 else 'US topic')
        japan = self.service.refresh(country_code='JP')
        usa = self.service.refresh(country_code='US')
        self.assertEqual([c.args[0] for c in self.client.place_trends.call_args_list], [23424856,23424977])
        self.client.trends.assert_not_called()
        self.client.available_regions.assert_called_once()
        self.assertTrue(japan['region_verified'])
        self.assertEqual(japan['region_name'], 'Japan')
        self.assertEqual(japan['operation'], 'trends/place')
        self.assertEqual(japan['rank_source'], 'response_order')
        self.assertEqual(self.service.latest('JP')['id'], japan['id'])
        self.assertEqual(self.service.latest('US')['id'], usa['id'])
        self.assertIsNone(self.service.latest('GB'))
        self.assertIsNone(self.service.latest(''))
        with self.assertRaises(TrendsBusy): self.service.refresh(country_code='JP')

    def test_unsupported_region_and_wrong_response_never_fall_back(self):
        self.client.available_regions.return_value = REGIONS
        self.client.place_trends.return_value = place_payload(23424977)
        with self.assertRaises(TrendsError): self.service.refresh(country_code='JP')
        with self.assertRaises(TrendsError): self.service.refresh(country_code='GB')
        self.client.trends.assert_not_called()
        self.assertIsNone(self.service.latest())

    def test_rest_location_is_a_get_only_with_no_account_mutation(self):
        client = XTrendsClient('auth_token=TEST; ct0=TEST')
        response = Mock(status_code=200); response.json.return_value = place_payload()
        try:
            with patch.object(client, '_headers', return_value={}), patch.object(client.session, 'get', return_value=response) as get, patch.object(client.session, 'post') as post:
                client.place_trends(23424856)
                self.assertEqual(get.call_args.args[0], 'https://x.com/i/api/1.1/trends/place.json')
                self.assertEqual(get.call_args.kwargs['params'], {'id':23424856})
                post.assert_not_called()
                response.status_code = 403
                with self.assertRaises(TrendsError): client.place_trends(23424856)
        finally: client.close()

    def test_region_http_contract_and_cache_selection(self):
        self.client.available_regions.return_value = REGIONS
        self.client.place_trends.return_value = place_payload()
        app = FastAPI(); router, _ = create_router(self.service); app.include_router(router)
        with TestClient(app) as http:
            options = http.get('/api/twitter/trends/regions').json()['regions']
            self.assertEqual(options[:20], region_options(REGIONS)[:20])
            self.assertEqual(next(item for item in options if item['code']=='JP')['woeid'], 23424856)
            result = http.post('/api/twitter/trends/refresh', json={'country_code':'JP'}, headers={'Origin':'http://testserver'})
            self.assertEqual(result.status_code, 200)
            self.assertEqual(result.json()['snapshot']['country_code'], 'JP')
            self.assertIsNone(http.get('/api/twitter/trends/latest?country_code=US').json()['snapshot'])
            self.assertEqual(http.get('/api/twitter/trends/latest?country_code=JP').json()['snapshot']['region_woeid'], 23424856)
            self.assertEqual(http.post('/api/twitter/trends/refresh', json={'country_code':'JAPAN'}, headers={'Origin':'http://testserver'}).status_code, 422)

    def test_screenshot_priority_and_original_list_are_covered(self):
        expected = 'IN ES IT TH ID MX BR VN AU FR JP PL MY TR GB TW SG AE CO EG'.split()
        self.assertEqual(SUPPORTED_REGIONS, expected)
        self.assertEqual(len(set(SUPPORTED_REGIONS)), 20)
        self.assertTrue(set('IN ID ES FR TW VN IT JP TH MX MY SG'.split()).issubset(SUPPORTED_REGIONS))
        options = region_options(REGIONS)
        self.assertEqual([item['code'] for item in options[:20]], expected)
        self.assertEqual([item['priority'] for item in options[:20]], list(range(1,21)))
        self.assertEqual(options[15]['label'], 'TW 中国台湾 · 优先级 #16')
        self.assertFalse(options[15]['supported'])
        self.assertIsNone(options[15]['woeid'])
        self.assertEqual(next(item for item in options if item['code']=='US')['priority'], None)
        self.assertEqual(next(item for item in options if item['code']=='JP')['priority'], 11)
        future = region_options(REGIONS + [{'code':'TW', 'name':'Taiwan', 'woeid':23424971}])
        self.assertTrue(future[15]['supported'])
        self.assertEqual(future[15]['woeid'], 23424971)

    def test_priority_country_payloads_use_actual_upstream_woeids(self):
        actual = [{'code':code, 'name':name, 'woeid':100+index} for index,(code,name) in enumerate(PRIORITY_REGIONS) if code!='TW']
        self.client.available_regions.return_value = actual
        def response(woeid):
            result = place_payload(woeid)
            result[0]['locations'] = [{'name':next(item['name'] for item in actual if item['woeid']==woeid), 'woeid':woeid}]
            return result
        self.client.place_trends.side_effect = response
        for item in actual:
            with self.subTest(code=item['code']):
                result = self.service.refresh(country_code=item['code'])
                self.assertEqual(result['region_woeid'], item['woeid'])
                self.assertEqual(result['region_priority'], SUPPORTED_REGIONS.index(item['code'])+1)
                self.assertTrue(result['region_verified'])
        with self.assertRaisesRegex(TrendsError, 'TW 中国台湾'): self.service.refresh(country_code='TW')
        self.assertEqual(self.client.place_trends.call_count, 19)
        self.client.trends.assert_not_called()

    def test_routes_exports_origin_and_error_redaction(self):
        app = FastAPI(); router, _ = create_router(self.service); app.include_router(router)
        with TestClient(app) as http:
            self.assertIsNone(http.get('/api/twitter/trends/latest').json()['snapshot'])
            self.assertEqual(http.post('/api/twitter/trends/refresh', json={}).status_code, 403)
            self.assertEqual(http.post('/api/twitter/trends/refresh', json={}, headers={'Origin':'https://evil.com'}).status_code, 403)
            response = http.post('/api/twitter/trends/refresh', json={}, headers={'Origin':'http://testserver'})
            self.assertEqual(response.status_code, 200)
            sid = response.json()['snapshot']['id']
            export = http.get(f'/api/twitter/trends/{sid}/export')
            self.assertNotIn('raw_pages', export.json())
            self.assertIn('attachment', export.headers['content-disposition'])
            self.assertEqual(http.get(f'/api/twitter/trends/{sid}/export?format=csv').status_code, 200)
            self.assertEqual(http.get(f'/api/twitter/trends/{sid}/export?format=exe').status_code, 400)
            self.assertEqual(http.get('/api/twitter/trends/unknown/export').status_code, 404)
            self.service._last_request = 0
            self.client.trends.side_effect = RuntimeError('PRIVATE_COOKIE')
            failure = http.post('/api/twitter/trends/refresh', json={}, headers={'Origin':'http://testserver'})
            self.assertEqual(failure.status_code, 502)
            self.assertNotIn('PRIVATE_COOKIE', failure.text)
            self.assertIsNotNone(http.get('/api/twitter/trends/latest').json()['snapshot'])


if __name__ == '__main__': unittest.main()
