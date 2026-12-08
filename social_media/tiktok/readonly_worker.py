"""Private subprocess protocol. Not a user-facing publishing/API entrypoint."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import importlib.util
import json
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlsplit

READ_PATHS = {'/api/post/item_list/', '/api/comment/list/', '/api/comment/list/reply/'}
READ_METHODS = {'get_user_info', 'get_user_posted', 'get_video_detail',
                'get_comments', 'get_comment_replies'}


class TransportFailure(Exception):
    pass


def permitted_url(url):
    p = urlsplit(str(url))
    return (p.scheme == 'https' and p.hostname == 'www.tiktok.com'
            and not p.username and not p.password and p.port in (None, 443)
            and (p.path in READ_PATHS or re.fullmatch(r'/@[\w.-]+(?:/video/\d{10,30})?/?', p.path)))


def execute(payload):
    if payload.get('method') not in READ_METHODS:
        return {'ok': False, 'code': 'blocked'}
    # Isolation avoids upstream's `utils`, `api`, `builder` colliding with this repo.
    sys.path.insert(0, payload['checkout'])
    try:
        from builder.auth import TiktokAuth, BrowserEvidenceError
        # api/__init__.py imports legacy publishing/IM modules and incompatible
        # protobuf bindings. Load only the reviewed facade, without that wrapper.
        spec = importlib.util.spec_from_file_location(
            '_tiktok_read_facade', Path(payload['checkout']) / 'api' / 'tiktok_web.py')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        TiktokWebAPI = module.TiktokWebAPI
        from utils import http_client
        from curl_cffi import requests
    except ImportError:
        return {'ok': False, 'code': 'dependency'}
    proxy = payload.get('proxy', '')
    proxies = {'http': proxy, 'https': proxy} if proxy and proxy.lower() != 'direct' else {}
    session = requests.Session(impersonate='chrome', trust_env=False, default_headers=False)

    def read_request(method, url, **kwargs):
        if method.upper() != 'GET' or not permitted_url(url):
            raise TransportFailure('blocked')
        kwargs.pop('allow_redirects', None)
        kwargs.pop('proxies', None)
        kwargs.pop('timeout', None)
        response = None
        for attempt in range(3):
            try:
                response = session.request('GET', url, **kwargs, allow_redirects=False,
                                           proxies=proxies, timeout=payload['timeout'])
                break
            except Exception:
                if attempt == 2:
                    raise TransportFailure('network') from None
                time.sleep(0.5 * (attempt + 1))
        if not 200 <= response.status_code < 300:
            raise TransportFailure('http')
        if not response.content:
            raise TransportFailure('empty')
        if 'text/html' in response.headers.get('content-type', '') and 'SlardarWAF' in response.text:
            raise TransportFailure('waf')
        return response

    http_client.request = read_request
    http_client.get = lambda url, **kw: read_request('GET', url, **kw)
    http_client.post = lambda url, **kw: read_request('POST', url, **kw)
    try:
        runtime = dict(payload['runtime'])
        cookie = runtime.pop('cookie')
        auth = TiktokAuth.from_cookie(cookie, **runtime)
        if payload['method'] not in {'get_user_info', 'get_video_detail'}:
            auth.require_browser_profile()
        data = getattr(TiktokWebAPI(auth, timeout=payload['timeout']), payload['method'])(**payload['kwargs'])
        return {'ok': True, 'data': data, 'cookie_update': auth.cookie_str}
    except TransportFailure as exc:
        return {'ok': False, 'code': exc.args[0]}
    except BrowserEvidenceError:
        return {'ok': False, 'code': 'session'}
    except Exception:
        return {'ok': False, 'code': 'upstream'}
    finally:
        session.close()


def main():
    try:
        payload = json.load(sys.stdin)
        # Third-party diagnostics must never echo cookies or signed URLs to stdout.
        with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
            result = execute(payload)
    except Exception:
        result = {'ok': False, 'code': 'upstream'}
    sys.stdout.write(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
