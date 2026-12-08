from common.platform_repository import save_comments, save_content, save_creator as _save_creator

async def update_tieba_note(note_detail): return await save_content("tieba", note_detail)
async def batch_update_tieba_note_comments(note_id, comments): return await save_comments("tieba", comments)
async def save_creator(user_info): return await _save_creator("tieba", user_info)
async def batch_update_tieba_notes(notes):
    for note in notes: await save_content("tieba", note)
