"""Creative Center response contract shared by the CLI and hotspot adapters."""


def hashtag_page(data):
    """Return raw public items and pagination; never surface server error text."""
    if not isinstance(data, dict):
        raise ValueError('TikTok 返回格式异常')
    if isinstance(data.get('BaseResp'), dict):
        ok = data['BaseResp'].get('StatusCode') == 0
        rows = data.get('items')
        paging = data.get('pagination') or {}
        more = paging.get('hasMore', False) if isinstance(paging, dict) else False
    else:
        ok = data.get('code') == 0
        nested = data.get('data') or {}
        rows = nested.get('list') if isinstance(nested, dict) else None
        more = nested.get('has_more', False) if isinstance(nested, dict) else False
    if not ok:
        raise ValueError('TikTok 拒绝请求，请核对 Creative Center Cookie、CSRF 和账号权限')
    if not isinstance(rows, list):
        raise ValueError('TikTok 榜单结构变化或未返回 items/list')
    return rows, more in (True, 1, '1', 'true')
