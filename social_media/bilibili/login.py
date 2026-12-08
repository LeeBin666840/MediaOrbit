# 声明：本代码仅供学习和研究目的使用。使用者应遵守以下原则：  
# 1. 不得用于任何商业用途。  
# 2. 使用时应遵守目标平台的使用条款和robots.txt规则。  
# 3. 不得进行大规模爬取或对平台造成运营干扰。  
# 4. 应合理控制请求频率，避免给目标平台带来不必要的负担。   
# 5. 不得用于任何非法或不当的用途。
#   
# 详细许可条款请参阅项目根目录下的LICENSE文件。  
# 使用本代码即表示您同意遵守上述原则和LICENSE中的所有条款。  


# -*- coding: utf-8 -*-
# @Author  : relakkes@gmail.com
# @Time    : 2023/12/2 18:44
# @Desc    : bilibli登录实现类

import asyncio
import functools
import sys
from typing import Optional

from playwright.async_api import BrowserContext, Page
from tenacity import (RetryError, retry, retry_if_result, stop_after_attempt,
                      wait_fixed)

from common import crawler_settings as config
from common.crawler_contracts import AsyncLogin as AbstractLogin
from common import media_utils as utils


class BilibiliLogin(AbstractLogin):
    def __init__(self,
                 login_type: str,
                 browser_context: BrowserContext,
                 context_page: Page,
                 login_phone: Optional[str] = "",
                 cookie_str: str = ""
                 ):
        self.login_type = login_type
        self.browser_context = browser_context
        self.context_page = context_page
        self.login_phone = login_phone
        self.cookie_str = cookie_str

    async def begin(self):
        """Start login bilibili"""
        utils.logger.info("[BilibiliLogin.begin] Begin login Bilibili ...")
        if self.login_type == "qrcode":
            await self.login_by_qrcode()
        elif self.login_type == "phone":
            await self.login_by_mobile()
        elif self.login_type == "cookie":
            await self.login_by_cookies()
        else:
            raise ValueError(
                "[BilibiliLogin.begin] Invalid Login Type Currently only supported qrcode or phone or cookie ...")

    @retry(stop=stop_after_attempt(600), wait=wait_fixed(1), retry=retry_if_result(lambda value: value is False))
    async def check_login_state(self) -> bool:
        """
            Check if the current login status is successful and return True otherwise return False
            retry decorator will retry 20 times if the return value is False, and the retry interval is 1 second
            if max retry times reached, raise RetryError
        """
        current_cookie = await self.browser_context.cookies()
        _, cookie_dict = utils.convert_cookies(current_cookie)
        if cookie_dict.get("SESSDATA", "") or cookie_dict.get("DedeUserID"):
            return True
        return False

    async def login_by_qrcode(self):
        """login bilibili website and keep webdriver login state"""
        utils.logger.info("[BilibiliLogin.login_by_qrcode] Begin login bilibili by qrcode ...")

        # B站新版首页会自动弹出登录弹窗，先等待弹窗出现
        await asyncio.sleep(2)

        # 尝试多个可能的登录按钮选择器（兼容新旧版本）
        login_button_selectors = [
            "//div[@class='right-entry__outside go-login-btn']//div",
            "//span[contains(text(),'登录')]",
            "//div[contains(@class,'header-login-entry')]",
            "//li[contains(@class,'header-login-entry')]",
        ]
        for selector in login_button_selectors:
            try:
                login_btn = self.context_page.locator(selector)
                if await login_btn.count() > 0 and await login_btn.first.is_visible():
                    utils.logger.info(f"[BilibiliLogin.login_by_qrcode] Found login button: {selector}")
                    await login_btn.first.click()
                    await asyncio.sleep(2)
                    break
            except Exception:
                continue

        # 尝试多个可能的二维码选择器（兼容新旧版本）
        qrcode_selectors = [
            "//div[@class='login-scan-box']//img",
            "//div[contains(@class,'login-scan')]//img",
            "//img[contains(@class,'qrcode')]",
            "//div[contains(@class,'qrcode')]//img",
            "//div[contains(@class,'bili-mini-login')]//img",
            "//img[contains(@src,'qrcode') or contains(@src,'QR')]",
        ]
        base64_qrcode_img = None
        for selector in qrcode_selectors:
            try:
                base64_qrcode_img = await utils.find_login_qrcode(
                    self.context_page,
                    selector=selector
                )
                if base64_qrcode_img:
                    utils.logger.info(f"[BilibiliLogin.login_by_qrcode] Found QR code with: {selector}")
                    break
            except Exception as e:
                utils.logger.info(f"[BilibiliLogin.login_by_qrcode] Try selector {selector} failed: {e}")
                continue

        if not base64_qrcode_img:
            utils.logger.error("[BilibiliLogin.login_by_qrcode] QR code not found - B站 page may have changed layout. Try cookie login instead.")
            raise RuntimeError("B站登录二维码未找到，页面结构可能已变更，请尝试使用Cookie登录")

        # show login qrcode
        partial_show_qrcode = functools.partial(utils.show_qrcode, base64_qrcode_img)
        asyncio.get_running_loop().run_in_executor(executor=None, func=partial_show_qrcode)

        utils.logger.info(f"[BilibiliLogin.login_by_qrcode] Waiting for scan code login, remaining time is 600s")
        try:
            await self.check_login_state()
        except RetryError:
            utils.logger.error("[BilibiliLogin.login_by_qrcode] Login bilibili failed by qrcode login method ...")
            raise RuntimeError("B站扫码登录超时或失败")

        wait_redirect_seconds = 5
        utils.logger.info(
            f"[BilibiliLogin.login_by_qrcode] Login successful then wait for {wait_redirect_seconds} seconds redirect ...")
        await asyncio.sleep(wait_redirect_seconds)

    async def login_by_mobile(self):
        pass

    async def login_by_cookies(self):
        utils.logger.info("[BilibiliLogin.login_by_cookies] Begin login bilibili by cookie ...")
        cookie_dict = utils.convert_str_cookie_to_dict(self.cookie_str)
        if not cookie_dict:
            raise RuntimeError("Cookie字符串为空，请检查是否已正确填入Cookie")
        for key, value in cookie_dict.items():
            await self.browser_context.add_cookies([{
                'name': key,
                'value': value,
                'domain': ".bilibili.com",
                'path': "/"
            }])
        utils.logger.info(f"[BilibiliLogin.login_by_cookies] Injected {len(cookie_dict)} cookies, verifying...")
        # Refresh page to apply cookies
        await self.context_page.reload()
        await asyncio.sleep(2)


