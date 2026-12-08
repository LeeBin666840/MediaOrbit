"""通过 TikTok 页面自身的安全 SDK 执行只读 Web API 请求。

TikTok 的作品列表签名会随 SDK、时间、请求计数和浏览器会话变化。这里不
重放抓包签名，也不在 Python 中伪造安全字段；只复用当前页面已经发出的
业务参数模板，并让页面包装过的 ``fetch`` 在发送瞬间追加动态签名。
"""

from __future__ import annotations

import time
from typing import Any


class TikTokBrowserAPIError(RuntimeError):
    """TikTok 页面运行时没有返回可用的公开 API 数据。"""


def check_page_access(page: Any) -> None:
    """只读取页面状态；校验页必须由用户处理，不能当作空榜/零评论。"""
    state = page.run_js("""return {
        wafShell: !document.body && document.documentElement.outerHTML.includes('SlardarWAF'),
        login: location.pathname.startsWith('/login'),
        denied: /http error 403|request is denied/i.test(document.body?.innerText || ''),
        challenge: !!document.querySelector('.captcha_verify_container, #captcha-verify-container')
    };""")
    if not isinstance(state, dict):
        return
    if state.get('wafShell') or state.get('denied'):
        raise TikTokBrowserAPIError(
            'TikTok 测试页面被访问校验拦截（WAF/403），并非没有数据；'
            '请在采集专用浏览器中确认页面、登录状态和代理，正常显示后再运行'
        )
    if state.get('login') or state.get('challenge'):
        raise TikTokBrowserAPIError(
            'TikTok 页面需要登录或人工验证；请在采集专用浏览器中手动完成后再运行'
        )


_FETCH_POSTS_JS = r"""
const cursor = String(arguments[0]);
const count = String(arguments[1]);
const expectedUser = String(arguments[2] || '').toLowerCase();
const entries = performance.getEntriesByType('resource')
  .filter(entry => entry.name.includes('/api/post/item_list/'))
  .map(entry => entry.name)
  .reverse();
let template = null;
for (const name of entries) {
  const candidate = new URL(name);
  const root = (candidate.searchParams.get('root_referer') || '').toLowerCase();
  if (!expectedUser || root.includes(`/@${expectedUser}`)) {
    template = candidate;
    break;
  }
}
if (!template) {
  return {ok: false, reason: 'no_request_template'};
}

// 动态签名和 msToken 必须由 webmssdk 在本次 fetch 中重新追加。保留旧值
// 或手工调用 frontierSign 都会形成重复参数，并被接口静默返回空体。
for (const key of ['X-Bogus', 'X-Gnarly', 'X-Dynosaur', '_signature', 'msToken']) {
  template.searchParams.delete(key);
}
template.searchParams.set('cursor', cursor);
template.searchParams.set('count', count);
const unsignedUrl = `${template.pathname}?${template.searchParams.toString()}`;

return fetch(unsignedUrl, {
  credentials: 'include',
  headers: {'accept': 'application/json, text/plain, */*'}
}).then(async response => {
  const text = await response.text();
  if (!text) {
    return {ok: false, reason: 'empty_body', httpStatus: response.status};
  }
  try {
    const data = JSON.parse(text);
    return {ok: true, httpStatus: response.status, data};
  } catch (_) {
    return {ok: false, reason: 'invalid_json', httpStatus: response.status};
  }
});
"""


def page_has_signing_runtime(page: Any) -> bool:
    try:
        return bool(page.run_js(
            "return !!(window.byted_acrawler && window.byted_acrawler.frontierSign)"
            " && !fetch.toString().includes('[native code]');"
        ))
    except Exception:
        return False


def wait_for_signing_runtime(page: Any, timeout: float = 15.0) -> bool:
    deadline = time.monotonic() + max(0.0, timeout)
    while time.monotonic() < deadline:
        if page_has_signing_runtime(page):
            return True
        time.sleep(.5)
    return page_has_signing_runtime(page)


def get_post_page(page: Any, *, username: str, cursor: str = "0",
                  count: int = 16) -> dict[str, Any]:
    """读取一页目标作者公开作品，不向 Python 暴露动态签名。"""
    if not wait_for_signing_runtime(page):
        raise TikTokBrowserAPIError("TikTok 页面签名运行时尚未就绪")
    try:
        result = page.run_js(
            _FETCH_POSTS_JS,
            str(cursor or "0"),
            max(1, min(int(count), 35)),
            str(username or ""),
        )
    except Exception as exc:
        raise TikTokBrowserAPIError(
            f"TikTok 页面内 API 执行失败：{type(exc).__name__}"
        ) from exc
    if not isinstance(result, dict) or not result.get("ok"):
        reason = result.get("reason", "unknown") if isinstance(result, dict) else "unknown"
        raise TikTokBrowserAPIError(f"TikTok 页面内 API 未返回数据：{reason}")
    data = result.get("data")
    if not isinstance(data, dict):
        raise TikTokBrowserAPIError("TikTok 页面内 API 响应格式异常")
    try:
        status_code = int(data.get("status_code") or 0)
    except (TypeError, ValueError):
        status_code = -1
    if status_code != 0:
        raise TikTokBrowserAPIError(f"TikTok 页面内 API 拒绝请求：status_code={status_code}")
    return data
