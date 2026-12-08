"""Async crawler contracts used by the integrated domestic platform engines."""

from abc import ABC, abstractmethod


class AsyncCrawler(ABC):
    @abstractmethod
    async def start(self): ...

    @abstractmethod
    async def search(self): ...


class AsyncLogin(ABC):
    @abstractmethod
    async def begin(self): ...

    @abstractmethod
    async def login_by_qrcode(self): ...

    @abstractmethod
    async def login_by_mobile(self): ...

    @abstractmethod
    async def login_by_cookies(self): ...


class AsyncApiClient(ABC):
    @abstractmethod
    async def request(self, method, url, **kwargs): ...

    @abstractmethod
    async def update_cookies(self, browser_context): ...
