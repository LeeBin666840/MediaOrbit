import os
import sys
from datetime import datetime
from loguru import logger
from DrissionPage import ChromiumPage


def main():
    note_url = (sys.argv[1] if len(sys.argv) > 1 else os.getenv("XHS_NOTE_URL", "")).strip()
    if not note_url:
        raise SystemExit("请传入小红书笔记链接，或设置环境变量 XHS_NOTE_URL")
    dp = ChromiumPage()
    dp.listen.start('comment/page')
    dp.get(note_url)
    for page in range(1, 20):
        logger.info(f'正在采集第{page}页数据'.center(50, '-'))
        response = dp.listen.wait().response
        comments = response.body['data']['comments']
        for item in comments:
            create_time = item['create_time']
            date = str(datetime.fromtimestamp(int(create_time / 1000)))
            record = {
                '昵称': item['user_info']['nickname'],
                '地区': item['ip_location'],
                '日期': date,
                '点赞': item['like_count'],
                '回复': item['sub_comment_count'],
                '评论': item['content'],
            }
            logger.success(record)
        cursor = response.body['data']['cursor']
        next_page = dp.ele(f'css:#comment-{cursor}')
        dp.scroll.to_see(next_page)


if __name__ == '__main__':
    main()
