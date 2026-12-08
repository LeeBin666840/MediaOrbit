"""Independent, read-only X Trending snapshot endpoints."""
import json
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field

from social_media.twitter.trends import TrendsBusy, TrendsError, TrendsService, public_snapshot, snapshot_csv
from social_media.twitter.trend_regions import region_options


class RefreshRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    region_note: str = Field(default="", max_length=100)
    country_code: str = Field(default="", pattern=r"^(?:[A-Z]{2}|WORLD)?$")
    max_pages: int = Field(default=3, ge=1, le=5, strict=True)


def create_router(service=None):
    router = APIRouter(prefix="/api/twitter/trends", tags=["X trends"])
    service = service or TrendsService()

    @router.get("/latest")
    def latest(country_code: str | None = None):
        try:
            return {"snapshot": public_snapshot(service.latest(country_code))}
        except Exception as exc:
            raise HTTPException(500, "本机快照读取失败，请检查 output/state/twitter_trends") from exc

    @router.get("/regions")
    def regions():
        try:
            return {"regions": region_options(service.regions())}
        except Exception as exc:
            raise HTTPException(502, "无法获取 X 可用国家列表，请检查本机 Cookie 和代理；未修改账号地区") from exc

    @router.post("/refresh")
    def refresh(body: RefreshRequest, request: Request):
        origin = urlsplit(request.headers.get("origin", ""))
        if origin.scheme != request.url.scheme or origin.netloc != request.url.netloc:
            raise HTTPException(403, "热榜刷新只接受当前控制台的同源请求")
        try:
            return {"snapshot": public_snapshot(service.refresh(body.region_note, body.max_pages, body.country_code))}
        except TrendsBusy as exc:
            raise HTTPException(429, str(exc)) from exc
        except TrendsError as exc:
            raise HTTPException(502, str(exc)) from exc
        except Exception as exc:
            # Upstream error bodies may contain private request context.
            raise HTTPException(502, "热榜读取失败，请检查本机 X Cookie、代理及接口状态。旧快照仍保留，未覆盖。") from exc

    @router.get("/{snapshot_id}/export")
    def export(snapshot_id: str, format: str = "json"):
        if format not in {"csv", "json"}:
            raise HTTPException(400, "仅支持 CSV 或 JSON")
        try:
            snapshot = public_snapshot(service.get(snapshot_id))
        except (FileNotFoundError, ValueError):
            raise HTTPException(404, "未找到榜单快照")
        text = snapshot_csv(snapshot) if format == "csv" else json.dumps(snapshot, ensure_ascii=False, indent=2)
        return Response(text, media_type="text/csv" if format == "csv" else "application/json",
                        headers={"Content-Disposition": f'attachment; filename="x_trends_{snapshot_id}.{format}"'})

    return router, service
