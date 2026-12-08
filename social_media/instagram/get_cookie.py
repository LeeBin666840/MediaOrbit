"""从本地环境变量建立 Instaloader session；仓库内不保存真实 Cookie。"""

import os

import instaloader
from common.env import load_project_env, required_env


load_project_env()


def main():
    proxy_url = os.getenv("INSTAGRAM_PROXY", "http://127.0.0.1:7890").strip()
    if proxy_url:
        os.environ["http_proxy"] = proxy_url
        os.environ["https_proxy"] = proxy_url

    user_id = required_env("INSTAGRAM_USER_ID")
    session_id = required_env("INSTAGRAM_SESSION_ID")
    csrf_token = required_env("INSTAGRAM_CSRF_TOKEN")
    mid = os.getenv("INSTAGRAM_MID", "").strip()
    ig_did = os.getenv("INSTAGRAM_IG_DID", "").strip()
    my_username = required_env("INSTAGRAM_USERNAME")
    target_username = os.getenv("INSTAGRAM_TARGET_USERNAME", my_username).strip()

    loader = instaloader.Instaloader(fatal_status_codes=[401], quiet=False)
    loader.context._session.cookies.set("sessionid", session_id, domain=".instagram.com")
    loader.context._session.cookies.set("csrftoken", csrf_token, domain=".instagram.com")
    loader.context._session.cookies.set("ds_user_id", user_id, domain=".instagram.com")
    if mid:
        loader.context._session.cookies.set("mid", mid, domain=".instagram.com")
    if ig_did:
        loader.context._session.cookies.set("ig_did", ig_did, domain=".instagram.com")

    try:
        print("正在验证 Instagram 登录态...")
        profile = instaloader.Profile.from_username(loader.context, target_username)
        print(f"验证成功，账号 ID: {profile.userid}")
        # Session 文件属于敏感输出，写到统一且被 Git 忽略的浏览器数据目录。
        from common.paths import browser_data_dir

        session_file = browser_data_dir("instagram") / "instaloader.session"
        loader.save_session_to_file(filename=str(session_file))
        print(f"Session 已保存到: {session_file}")
    except Exception as exc:
        print(f"验证失败: {exc}")


if __name__ == "__main__":
    main()
