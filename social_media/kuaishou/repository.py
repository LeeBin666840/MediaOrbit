from common.crawler_context import source_keyword_var
from common.platform_repository import save_comments, save_content, save_creator as _save_creator


async def update_kuaishou_video(video_item):
    photo, author = video_item.get("photo") or {}, video_item.get("author") or {}
    video_id = photo.get("id")
    if not video_id: return False
    return await save_content("kuaishou", {
        "video_id": video_id, "video_type": str(video_item.get("type") or ""),
        "title": photo.get("caption", "")[:500], "desc": photo.get("caption", "")[:500],
        "create_time": photo.get("timestamp"), "user_id": author.get("id"),
        "nickname": author.get("name"), "avatar": author.get("headerUrl", ""),
        "liked_count": photo.get("realLikeCount", 0), "viewd_count": photo.get("viewCount", 0),
        "video_url": f"https://www.kuaishou.com/short-video/{video_id}",
        "video_cover_url": photo.get("coverUrl", ""), "video_play_url": photo.get("photoUrl", ""),
        "source_keyword": source_keyword_var.get(),
    })


async def batch_update_ks_video_comments(video_id, comments):
    return await save_comments("kuaishou", [{
        "comment_id": item.get("commentId"), "create_time": item.get("timestamp"),
        "video_id": video_id, "content": item.get("content"), "user_id": item.get("authorId"),
        "nickname": item.get("authorName"), "avatar": item.get("headurl"),
        "sub_comment_count": item.get("subCommentCount", 0),
    } for item in comments or []])


async def save_creator(user_id, creator):
    counts, profile = creator.get("ownerCount") or {}, creator.get("profile") or {}
    return await _save_creator("kuaishou", {
        "user_id": user_id, "nickname": profile.get("user_name"), "avatar": profile.get("headurl"),
        "desc": profile.get("user_text"), "follows": counts.get("follow"), "fans": counts.get("fan"),
        "interaction": counts.get("photo_public"),
    })
