"""导入各平台 adapter 以触发 @register 注册。新增平台在这里加一行。"""
from core.sources import demo  # noqa: F401
from social_media.xiaohongshu import adapter as xiaohongshu_adapter  # noqa: F401
from social_media.instagram import adapter as instagram_adapter  # noqa: F401
from social_media.tiktok import adapter as tiktok_adapter  # noqa: F401
from social_media.douyin import adapter as douyin_adapter  # noqa: F401
from social_media.youtube import adapter as youtube_adapter  # noqa: F401
from social_media.facebook import adapter as facebook_adapter  # noqa: F401
from social_media.twitter import adapter as twitter_adapter  # noqa: F401
from social_media.bilibili import adapter as bilibili_adapter  # noqa: F401
from social_media.kuaishou import adapter as kuaishou_adapter  # noqa: F401
from social_media.weibo import adapter as weibo_adapter  # noqa: F401
from social_media.tieba import adapter as tieba_adapter  # noqa: F401
from social_media.zhihu import adapter as zhihu_adapter  # noqa: F401
from social_media.channels import adapter as channels_adapter  # noqa: F401
