import logging
import re
import time
from collections import OrderedDict
from threading import Lock
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from bianliang.config import Settings
from bianliang.providers.security import protect_http_logs

PREFIX = "/api/v2/maps"
SERVICE_HOST = f"{PREFIX}/_AMapService"
PATHS = frozenset({
    "v4/map/styles", "v4/map/styles/light", "v4/geolocation/sdk",
    "v3/log/init", "v3/ip", "v3/assistant/coordinate/convert",
    "v3/place/text", "v3/place/around", "v3/place/detail",
    "v5/place/text", "v5/place/around", "v5/place/detail",
    "v3/direction/walking", "v3/direction/driving", "v3/direction/transit/integrated",
    "v5/direction/walking", "v5/direction/driving", "v5/direction/transit/integrated",
})
MEDIA_TYPES = frozenset({"application/json", "text/plain", "application/octet-stream",
                         "application/javascript", "text/javascript"})
NO_STORE = {"Cache-Control": "no-store, private", "Referrer-Policy": "same-origin",
            "X-Content-Type-Options": "nosniff"}
router = APIRouter(prefix=PREFIX, tags=["maps"])
rates: OrderedDict[str, tuple[int, float]] = OrderedDict()
rate_lock = Lock()


class MapAccessLog(logging.Filter):
    def filter(self, record):
        if isinstance(record.args, tuple) and len(record.args) == 5:
            client, method, target, version, status = record.args
            if isinstance(target, str) and target.startswith(f"{PREFIX}/"):
                record.args = (client, method, target.split("?", 1)[0], version, status)
        return True


logging.getLogger("uvicorn.access").addFilter(MapAccessLog())


def error(status: int, detail: str) -> HTTPException:
    return HTTPException(status, detail, headers=NO_STORE)


def credentials(settings: Settings) -> tuple[str, str] | None:
    key = settings.amap_js_key.get_secret_value().strip()
    code = settings.amap_js_security_code.get_secret_value().strip()
    if not all(re.fullmatch(r"[a-fA-F0-9]{32}", value) for value in (key, code)):
        return None
    if key.lower() == settings.amap_web_service_key.get_secret_value().strip().lower():
        return None
    return key, code


def boundary(request: Request):
    rejection = "地图服务仅供本站使用"
    if request.headers.get("sec-fetch-site") == "cross-site":
        raise error(403, rejection)
    for header in ("origin", "referer"):
        for supplied in request.headers.getlist(header):
            try:
                parsed = urlsplit(supplied)
            except ValueError:
                raise error(403, rejection) from None
            if (parsed.scheme, parsed.netloc) != (request.url.scheme, request.url.netloc):
                raise error(403, rejection)
    client_ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    with rate_lock:
        count, since = rates.pop(client_ip, (0, now))
        if now - since >= 60:
            count, since = 0, now
        rates[client_ip] = count + 1, since
        if len(rates) > 1024:
            rates.popitem(last=False)
        if count >= 120:
            raise error(429, "地图请求过于频繁，请稍后再试")


@router.get("/config")
def config(request: Request):
    boundary(request)
    configured = credentials(Settings())
    return JSONResponse({"configured": configured is not None, "version": "2.0",
                         "key": configured[0] if configured else None, "service_host": SERVICE_HOST,
                         "reason": None if configured else "尚未配置有效的高德 JS API Key 和安全代理密钥"},
                        headers=NO_STORE)


def query_parameters(request: Request, key: str) -> tuple[dict[str, str], str | None]:
    pairs = list(request.query_params.multi_items())
    if len(request.scope.get("query_string", b"")) > 4096 or len(pairs) > 40:
        raise error(400, "地图参数过长")
    params: dict[str, str] = {}
    seen: dict[str, str] = {}
    for name, value in pairs:
        normalized = name.lower()
        if normalized in {"jscode", "url", "host", "target", "redirect"}:
            raise error(400, "不允许的地图参数")
        if normalized in seen:
            if normalized == "s" and seen[normalized] == value:
                continue
            raise error(400, "不允许的地图参数")
        seen[normalized] = value
        if normalized != "key":
            params[name] = value
    callback = seen.get("callback")
    if callback and not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$.]{0,79}", callback):
        raise error(400, "不允许的回调参数")
    if "key" in seen and seen["key"] != key:
        raise error(403, "地图 Key 不匹配")
    return params, callback


def upstream_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False)


@router.get("/_AMapService/{path:path}")
async def proxy(path: str, request: Request):
    boundary(request)
    if path not in PATHS:
        raise error(404, "不支持的地图接口")
    settings = Settings()
    configured = credentials(settings)
    if configured is None:
        raise error(503, "地图安全代理尚未配置")
    key, code = configured
    params, callback = query_parameters(request, key)
    host = "webapi.amap.com" if path.startswith("v4/map/styles") else "restapi.amap.com"
    secrets = (key, code, settings.amap_web_service_key.get_secret_value().strip())
    protect_http_logs(*secrets)
    try:
        async with upstream_client() as client:
            async with client.stream("GET", f"https://{host}/{path}", params={**params, "key": key, "jscode": code},
                                     headers={"Accept": "application/json, text/plain, */*"}) as upstream:
                if upstream.status_code != 200:
                    raise error(502, "地图服务暂不可用")
                media = upstream.headers.get("content-type", "application/json").split(";", 1)[0].strip()
                if media not in MEDIA_TYPES:
                    raise error(502, "地图响应格式异常")
                content = bytearray()
                async for chunk in upstream.aiter_bytes():
                    content.extend(chunk)
                    if len(content) > 2 * 1024 * 1024:
                        raise error(502, "地图响应过大")
                for secret in secrets:
                    if secret:
                        content = content.replace(secret.encode(), b"[redacted]")
                return Response(bytes(content), media_type="application/javascript" if callback else media,
                                headers=NO_STORE)
    except httpx.HTTPError:
        raise error(502, "地图连接失败，请稍后重试") from None
