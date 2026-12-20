# -*- coding: utf-8 -*-
"""WatchDog 服务端（FastAPI）。

启动方式：
    cd server && python3 -m uvicorn app:app --host 0.0.0.0 --port 8000
或：
    cd server && python3 app.py

页面：http://<服务器IP>:8000/
"""

from __future__ import annotations

import hmac
import logging
import time
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Any, Optional
from zoneinfo import ZoneInfo

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from monitor import Monitor
from notifier import EmailNotifier
from settings import SERVER_DIR, Settings, get_settings
from store import ClientStore

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
logger = logging.getLogger("watchdog")

STATIC_DIR = SERVER_DIR / "static"


class HeartbeatPayload(BaseModel):
    """客户端心跳请求体。"""

    client_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9._:-]+$",
        description="客户端唯一标识，只允许字母、数字、点、下划线、冒号和连字符",
    )
    hostname: str = Field("", max_length=255)
    platform: str = Field("", max_length=255)
    version: str = Field("", max_length=64)
    uptime_seconds: Optional[float] = Field(None, ge=0)
    # 预留给后续 GPU 上报；当前客户端不采集，服务端仅接受不落库
    gpu: Optional[dict[str, Any]] = None


def _tz(settings: Settings) -> ZoneInfo:
    return ZoneInfo(settings.timezone)


def _iso(timestamp: Optional[float], settings: Settings) -> Optional[str]:
    if timestamp is None:
        return None
    return datetime.fromtimestamp(float(timestamp), _tz(settings)).isoformat(
        timespec="seconds"
    )


def _client_view(
    row: dict[str, Any], now: float, settings: Settings
) -> dict[str, Any]:
    """把数据库行转换为前端 / API 使用的结构。"""
    threshold = settings.offline_threshold_seconds
    interval = settings.heartbeat_interval
    last_seen = float(row["last_seen"])
    age = max(0.0, now - last_seen)
    online = bool(row["online"]) and age <= threshold
    missed = max(0, int(age // interval))
    offline_since = row.get("offline_since")

    return {
        "client_id": row["client_id"],
        "hostname": row["hostname"] or row["client_id"],
        "ip": row["ip"] or "",
        "platform": row["platform"] or "",
        "version": row["version"] or "",
        "status": "online" if online else "offline",
        "first_seen_ts": float(row["first_seen"]),
        "last_seen_ts": last_seen,
        "last_seen_iso": _iso(last_seen, settings),
        "last_seen_ago": round(age, 1),
        "missed_heartbeats": missed,
        "heartbeat_count": int(row["heartbeat_count"]),
        "uptime_seconds": row["uptime_seconds"],
        "offline_since_ts": float(offline_since) if offline_since else None,
        "offline_for": round(max(0.0, now - float(offline_since)), 1)
        if offline_since
        else 0.0,
        "alert_count": int(row["alert_count"]),
        # alert_count 只在邮件真正发送成功后累加；邮件关闭时 alerted 也会置 1，
        # 因此前端必须同时检查 alert_count，避免显示“已发送”但实际未发。
        "email_alerted": (not online)
        and bool(row["alerted"])
        and int(row["alert_count"]) > 0,
    }


def _event_view(event: dict[str, Any], settings: Settings) -> dict[str, Any]:
    return {
        "id": event["id"],
        "client_id": event["client_id"],
        "hostname": event["hostname"] or event["client_id"],
        "event_type": event["event_type"],
        "message": event["message"],
        "created_at_ts": float(event["created_at"]),
        "created_at_iso": _iso(event["created_at"], settings),
    }


def _check_token(request: Request, settings: Settings) -> None:
    """配置了 WD_TOKEN 时校验心跳请求头。"""
    if not settings.token:
        return
    supplied = request.headers.get("X-Watchdog-Token", "")
    if not hmac.compare_digest(supplied, settings.token):
        raise HTTPException(
            status_code=401,
            detail="缺少或错误的心跳令牌 / invalid X-Watchdog-Token",
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """初始化数据库、监控任务与邮件通知器。"""
    settings = get_settings()
    store = ClientStore(settings.db_path)
    notifier = EmailNotifier(settings)
    monitor = Monitor(settings, store, notifier)
    app.state.settings = settings
    app.state.store = store
    app.state.notifier = notifier
    app.state.monitor = monitor

    if settings.email_enabled and not settings.email_configured:
        logger.warning(
            "邮件告警已开启但 SMTP/收件人配置不完整，离线时将记录发送失败事件"
        )
    await monitor.start()
    logger.info(
        "WatchDog 已启动：http://%s:%s/（客户端超时阈值 %s 秒）",
        settings.host,
        settings.port,
        settings.offline_threshold_seconds,
    )
    try:
        yield
    finally:
        await monitor.stop()
        store.close()


app = FastAPI(
    title="WatchDog",
    description="客户端心跳监控与邮件告警 / Client heartbeat watchdog",
    version="1.0.0",
    lifespan=lifespan,
)


@app.post("/api/heartbeat")
async def heartbeat(payload: HeartbeatPayload, request: Request) -> JSONResponse:
    """接收客户端心跳。"""
    settings: Settings = app.state.settings
    _check_token(request, settings)

    ip = request.client.host if request.client else ""
    if ip.startswith("::ffff:"):
        ip = ip[7:]
    now = time.time()
    result = app.state.store.record_heartbeat(
        client_id=payload.client_id,
        hostname=payload.hostname,
        ip=ip,
        platform_name=payload.platform,
        version=payload.version,
        uptime_seconds=payload.uptime_seconds,
        now=now,
    )
    response = JSONResponse(
        {
            "ok": True,
            "client_id": payload.client_id,
            "registered": result["is_new"],
            "recovered": result["was_offline"],
            "server_time": now,
            "server_time_iso": _iso(now, settings),
            "heartbeat_interval": settings.heartbeat_interval,
            "offline_after_misses": settings.offline_after_misses,
            "offline_threshold_seconds": settings.offline_threshold_seconds,
        }
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/status")
async def status(events: int = Query(20, ge=0, le=100)) -> JSONResponse:
    """页面主接口：客户端列表、统计、配置与最近事件。"""
    settings: Settings = app.state.settings
    store: ClientStore = app.state.store
    now = time.time()
    clients = [_client_view(row, now, settings) for row in store.list_clients()]
    online = sum(1 for client in clients if client["status"] == "online")
    offline = len(clients) - online
    total_beats = sum(client["heartbeat_count"] for client in clients)

    response = JSONResponse(
        {
            "server_time": now,
            "server_time_iso": _iso(now, settings),
            "timezone": settings.timezone,
            "site_name": settings.site_name,
            "clients": clients,
            "stats": {
                "total": len(clients),
                "online": online,
                "offline": offline,
                "total_heartbeats": total_beats,
            },
            "config": {
                "heartbeat_interval": settings.heartbeat_interval,
                "offline_after_misses": settings.offline_after_misses,
                "offline_threshold_seconds": settings.offline_threshold_seconds,
                "check_interval": settings.check_interval,
                "email_alerts": settings.email_enabled
                and settings.email_configured,
                "alert_repeat_minutes": settings.alert_repeat_minutes,
            },
            "events": [
                _event_view(event, settings) for event in store.recent_events(events)
            ]
            if events
            else [],
        }
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/clients")
async def clients() -> JSONResponse:
    """只返回客户端列表，便于脚本或其他系统集成。"""
    settings: Settings = app.state.settings
    now = time.time()
    data = [
        _client_view(row, now, settings)
        for row in app.state.store.list_clients()
    ]
    response = JSONResponse(
        {
            "server_time": now,
            "server_time_iso": _iso(now, settings),
            "clients": data,
        }
    )
    response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/api/health")
async def health() -> dict[str, Any]:
    """健康检查接口。"""
    return {"status": "ok", "time": time.time()}


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    """监控面板首页。"""
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico", include_in_schema=False)
async def favicon() -> Response:
    return Response(status_code=204)


# 静态资源放在最后挂载，避免覆盖 API 路由
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


if __name__ == "__main__":
    import uvicorn

    cfg = get_settings()
    uvicorn.run(app, host=cfg.host, port=cfg.port, log_level="info")
