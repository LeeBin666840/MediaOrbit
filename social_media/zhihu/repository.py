from common.platform_repository import save_comments, save_content, save_creator as _save_creator

async def update_zhihu_content(content): return await save_content("zhihu", content)
async def batch_update_zhihu_note_comments(comments): return await save_comments("zhihu", comments)
async def save_creator(creator): return await _save_creator("zhihu", creator)
async def batch_update_zhihu_contents(contents):
    for content in contents: await save_content("zhihu", content)
