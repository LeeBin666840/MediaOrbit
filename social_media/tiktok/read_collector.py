"""Bounded read-only pagination, normalization and persistence for TiktokApis."""
from __future__ import annotations

import time

from core.content_repository import ContentRepository
from social_media.tiktok.readonly_api import TikTokReadClient, TikTokReadError, tiktok_url
from social_media.tiktok.web_data import normalize_comment, normalize_creator, normalize_post, extract_video_id


class TikTokPartialError(TikTokReadError):
    def __init__(self, saved_count, message):
        self.saved_count = saved_count
        super().__init__(message)


def read_options(options):
    result = {'page_size': 20, 'max_pages': 20, 'max_comments': 20, 'max_replies': 20}
    limits = {'page_size': 35, 'max_pages': 100, 'max_comments': 1000, 'max_replies': 1000}
    for key, upper in limits.items():
        value = options.get(key, result[key])
        if type(value) is not int or not 1 <= value <= upper:
            raise ValueError(f'TikTok {key} 必须是 1–{upper} 的整数')
        result[key] = value
    return result


def unpack_page(data, key):
    if not isinstance(data, dict) or data.get('status_code') not in (None, 0, '0'):
        raise TikTokReadError('TikTok 返回业务错误，未当作空列表')
    rows = data.get(key)
    more = data.get('has_more', data.get('hasMore'))
    if not isinstance(rows, list) or more not in (False, True, 0, 1, '0', '1'):
        raise TikTokReadError('TikTok 分页响应缺少有效列表或 has_more')
    more = more in (True, 1, '1')
    cursor = data.get('cursor')
    if more and (cursor is None or str(cursor) == ''):
        raise TikTokReadError('TikTok 声明还有数据但未返回 cursor，停止分页')
    if any(not isinstance(row, dict) for row in rows):
        raise TikTokReadError('TikTok 分页列表包含无效记录')
    return rows, str(cursor) if cursor is not None else '', more


class ReadCollector:
    def __init__(self, ctx, *, client=None, repository=None, pause=time.sleep):
        self.ctx = ctx
        self.options = read_options(ctx.options)
        self.client = client or TikTokReadClient(auth_mode=ctx.login_type)
        self.repo = repository or ContentRepository()
        self.pause = pause
        self.posts = self.comments = 0
        self.comment_ids = set()

    def pages(self, method, *, key, limit, cursor='0', **kwargs):
        cursors = set()
        for index in range(self.options['max_pages']):
            if cursor in cursors:
                raise TikTokReadError('TikTok 返回重复 cursor，已停止，现有数据保留')
            cursors.add(cursor)
            if index:
                self.pause(1)
            response = self.client.call(method, cursor=cursor,
                                        count=str(min(self.options['page_size'], limit)), **kwargs)
            rows, next_cursor, more = unpack_page(response, key)
            yield rows
            if not more:
                return
            cursor = next_cursor
        raise TikTokReadError('已达到 max_pages，仍有更多数据；本轮未宣称全量完成')

    def save_post(self, item):
        record, creator = normalize_post(item, task_id=self.ctx.task_id, keyword=self.ctx.keyword)
        if not self.repo.upsert_content(record):
            raise TikTokReadError('TikTok 作品写入失败')
        if creator:
            self.repo.upsert_creator(creator)
        video = item.get('video') or {}
        media_url = video.get('playAddr') or video.get('downloadAddr')
        if isinstance(media_url, dict):
            candidates = media_url.get('urlList') or media_url.get('UrlList') or []
            media_url = candidates[0] if candidates else ''
        if isinstance(media_url, str) and media_url.startswith(('https://', 'http://')):
            self.repo.upsert_media({
                'platform': 'tiktok', 'remote_id': record['remote_id'] + ':video',
                'task_id': self.ctx.task_id, 'content_remote_id': record['remote_id'],
                'media_type': 'video', 'remote_url': media_url,
                'width': video.get('width', 0), 'height': video.get('height', 0),
                'duration': video.get('duration', 0), 'raw': {},
            })
        return record

    def save_comment(self, item, video_id, parent=''):
        record = normalize_comment(item, video_id=video_id, task_id=self.ctx.task_id)
        cid = record['remote_id']
        if not cid:
            raise TikTokReadError('TikTok 评论缺少 ID，不能可靠去重')
        key = (video_id, cid)
        if key in self.comment_ids:
            return False
        record['parent_remote_id'] = parent
        if not self.repo.upsert_comment(record):
            raise TikTokReadError('TikTok 评论写入失败')
        self.comment_ids.add(key)
        self.comments += 1
        return True

    def collect_comments(self, video_url, budget):
        video_id = extract_video_id(video_url)
        start = self.comments
        root = None
        if self.ctx.include_sub_comments:
            # root_referer is session navigation evidence, not an invented URL.
            root = getattr(self.client, 'root_referer', '')
            if not root:
                raise TikTokReadError('二级回复需要会话文件中的 root_referer（真实根导航视频 URL）')
            root = tiktok_url(root, video=True)
        self.ctx.emit_log('INFO', f'[tiktok] 读取评论：{video_url}；本视频总上限 {budget}（含回复）')
        for rows in self.pages('get_comments', key='comments', limit=budget,
                               aweme_id=video_id, referer=video_url):
            for item in rows:
                if self.comments - start >= budget:
                    return
                if not self.save_comment(item, video_id):
                    continue
                parent_id = str(item.get('cid') or item.get('id'))
                reply_count = item.get('reply_comment_total', item.get('replyCommentTotal', 0))
                if self.ctx.include_sub_comments and int(reply_count or 0) > 0 and self.comments - start < budget:
                    reply_budget = min(self.options['max_replies'], budget - (self.comments - start))
                    reply_start = self.comments
                    done = False
                    for replies in self.pages('get_comment_replies', key='comments', limit=reply_budget,
                                              cursor='1', item_id=video_id, comment_id=parent_id,
                                              referer=video_url, root_referer=root):
                        for reply in replies:
                            self.save_comment(reply, video_id, parent_id)
                            if self.comments - reply_start >= reply_budget:
                                done = True
                                break
                        if done:
                            break
                if self.comments - start >= budget:
                    return
            self.ctx.emit_log('INFO', f'[tiktok] 本视频已保存 {self.comments - start}/{budget} 条评论（含回复）')

    def run(self):
        if type(self.ctx.max_items) is not int or not 1 <= self.ctx.max_items <= 1000:
            raise ValueError('TikTok max_items 必须为 1–1000')
        try:
            if self.ctx.mode == 'detail':
                url = tiktok_url(self.ctx.keyword, video=True)
                if self.ctx.login_type == 'api_cookie':
                    item = self.client.call('get_video_detail', video_url=url)
                    if str(item.get('id') or '') != extract_video_id(url):
                        raise TikTokReadError('TikTok 详情响应的视频 ID 与请求不符')
                    self.save_post(item)
                    self.posts = 1
                    if self.ctx.include_comments:
                        self.collect_comments(url, self.ctx.max_items)
                    self.ctx.emit_log('INFO', f'[tiktok] 已保存作品 1 条、评论 {self.comments} 条；媒体仅记录直链')
                    return self.posts + self.comments
                if self.ctx.include_comments:
                    self.collect_comments(url, self.ctx.max_items)
                    return self.comments
                item = self.client.call('get_video_detail', video_url=url)
                if str(item.get('id') or '') != extract_video_id(url):
                    raise TikTokReadError('TikTok 详情响应的视频 ID 与请求不符')
                self.save_post(item)
                self.posts = 1
                return 1

            url = tiktok_url(self.ctx.keyword)
            profile = self.client.call('get_user_info', user_url=url)
            info = profile.get('userInfo') or profile
            user, stats = info.get('user') or {}, info.get('stats') or {}
            username = url.rsplit('/@', 1)[-1]
            if str(user.get('uniqueId') or '').lower() != username.lower() or not user.get('secUid'):
                raise TikTokReadError('TikTok 作者资料缺少匹配的用户名/secUid，未猜测作者 ID')
            self.repo.upsert_creator(normalize_creator(user, stats=stats, task_id=self.ctx.task_id))
            seen = set()
            for rows in self.pages('get_user_posted', key='itemList', limit=self.ctx.max_items,
                                   sec_uid=user['secUid'], referer=url):
                for item in rows:
                    video_id = str(item.get('id') or '')
                    if not video_id:
                        raise TikTokReadError('TikTok 作品缺少 ID')
                    if video_id in seen:
                        continue
                    author = item.get('author') or {}
                    if (author.get('uniqueId') and str(author['uniqueId']).lower() != username.lower()):
                        raise TikTokReadError('TikTok 作品作者与目标不符，停止写入')
                    record = self.save_post(item)
                    seen.add(video_id)
                    self.posts += 1
                    if self.ctx.include_comments:
                        video_url = f'{url}/video/{video_id}'
                        self.collect_comments(video_url, self.options['max_comments'])
                    self.ctx.emit_log('INFO', f'[tiktok] 已保存作品 {self.posts}/{self.ctx.max_items}；评论 {self.comments} 条')
                    if self.posts >= self.ctx.max_items:
                        return self.posts
            return self.posts
        except TikTokReadError as exc:
            count = self.posts if self.ctx.mode == 'creator' else self.comments + self.posts
            if count:
                raise TikTokPartialError(count, f'{exc}；已保存作品 {self.posts}、评论 {self.comments} 条') from None
            raise
