"""Local X publishing routes, deliberately separate from collection tasks."""
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field, ConfigDict, StrictBool

from social_media.twitter.publishing import PublicationService, validate_draft


class DraftRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mode: str = "thread"
    text: str = Field(min_length=1, max_length=100000)
    reply_to: str = Field(default="", max_length=300)
    interval: float = Field(default=2, ge=2, le=60, allow_inf_nan=False)
    allow_long: StrictBool = False


class ConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    token: str = Field(pattern=r"^[0-9a-f]{32}$")
    expected_account: str = Field(pattern=r"^\d+$")
    confirmed: StrictBool = False


def _same_origin(request: Request):
    """A third-party site must not trigger writes with the local server's cookie."""
    origin = request.headers.get("origin", "")
    parsed = urlsplit(origin)
    if parsed.scheme != request.url.scheme or parsed.netloc != request.url.netloc:
        raise HTTPException(403, "发布接口只接受当前控制台页面的同源请求")


def create_router(executor):
    router = APIRouter(prefix="/api/twitter/publish", tags=["X publishing"])
    service = PublicationService(lambda target, *args: executor.submit("twitter", target, *args))

    @router.post("/preview")
    def preview(body: DraftRequest, request: Request):
        _same_origin(request)
        try:
            draft = validate_draft(body.mode, body.text, body.reply_to, body.interval, body.allow_long)
            return service.prepare(draft)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        except Exception as exc:
            # Read-client HTTP errors can contain upstream response fragments;
            # don't echo them or any Cookie into a web response.
            raise HTTPException(502, "无法核对 X 账号或刷新发布接口；请检查本机 Cookie、代理及账号登录状态。未发布任何内容。") from exc

    @router.post("/start")
    def start(body: ConfirmRequest, request: Request):
        _same_origin(request)
        try:
            return service.start(body.token, confirmed=body.confirmed, expected_account=body.expected_account)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc

    @router.get("/history")
    def history():
        return {"publications": service.history()}

    @router.get("/{token}")
    def receipt(token: str):
        try:
            return service.get(token)
        except (FileNotFoundError, ValueError) as exc:
            raise HTTPException(404, "未找到发布记录") from exc

    return router, service
