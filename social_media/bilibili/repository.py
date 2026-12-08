from common.crawler_context import source_keyword_var
from common.platform_repository import save_comments, save_content, save_creator, save_media


async def update_bilibili_video(video_item):
    view = video_item.get("View") or {}
    owner, stat = view.get("owner") or {}, view.get("stat") or {}
    aid = str(view.get("aid") or "")
    bvid = str(view.get("bvid") or "")
    return await save_content("bilibili", {
        "video_id": aid, "video_type": "video", "title": view.get("title", "")[:500],
        "desc": view.get("desc", "")[:500], "create_time": view.get("pubdate"),
        "user_id": str(owner.get("mid") or ""), "nickname": owner.get("name", ""),
        "avatar": owner.get("face", ""), "liked_count": stat.get("like", 0),
        "video_play_count": stat.get("view", 0), "video_favorite_count": stat.get("favorite", 0),
        "video_share_count": stat.get("share", 0), "video_coin_count": stat.get("coin", 0),
        "video_danmaku": stat.get("danmaku", 0), "comments_count": stat.get("reply", 0),
        "video_url": f"https://www.bilibili.com/video/{bvid or f'av{aid}'}",
        "bvid": bvid,
        "video_cover_url": view.get("pic", ""), "source_keyword": source_keyword_var.get(),
    })


async def update_up_info(video_item):
    card_block = video_item.get("Card") or {}
    card = card_block.get("card") or {}
    return await save_creator("bilibili", {
        "user_id": str(card.get("mid") or ""), "nickname": card.get("name", ""),
        "sign": card.get("sign", ""), "avatar": card.get("face", ""),
        "total_fans": card.get("fans", 0), "total_liked": card_block.get("like_num", 0),
    })


async def update_creator_info(creator):
    """Store the public subset returned by the space or live-room API."""
    return await save_creator("bilibili", {
        "user_id": str(creator.get("mid") or creator.get("uid") or ""),
        "nickname": creator.get("name") or creator.get("uname") or "",
        "sign": creator.get("sign", ""),
        "avatar": creator.get("face", ""),
        "total_fans": (creator.get("fans") or 0),
    })


async def update_bilibili_public_record(record):
    """Store an already normalized public video/live record."""
    return await save_content("bilibili", record)


async def batch_update_bilibili_video_comments(video_id, comments):
    records = []
    for item in comments or []:
        member, content = item.get("member") or {}, item.get("content") or {}
        reply_control = item.get("reply_control") or {}
        records.append({
            "comment_id": str(item.get("rpid") or ""), "parent_comment_id": str(item.get("parent") or ""),
            "create_time": item.get("ctime"), "video_id": str(video_id),
            "content": content.get("message", ""), "user_id": str(member.get("mid") or ""),
            "nickname": member.get("uname", ""), "sub_comment_count": item.get("rcount", 0),
            "like_count": item.get("like", 0), "ip_location": reply_control.get("location", ""),
        })
    return await save_comments("bilibili", records)


async def store_video(aid, content, extension_file_name): return await save_media("bilibili", str(aid), content, extension_file_name)
async def batch_update_bilibili_creator_fans(creator_info, contacts): return 0
async def batch_update_bilibili_creator_followings(creator_info, contacts): return 0
async def batch_update_bilibili_creator_dynamics(creator_info, dynamics): return 0
