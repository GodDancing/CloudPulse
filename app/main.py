from __future__ import annotations

import logging
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import Depends, FastAPI, HTTPException, Query, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from app import __version__
from app.auth import AuthManager
from app.config import settings
from app.database import Database, utc_now_iso
from app.services.apple_music import (
    AppleMusicClient,
    AppleMusicError,
    fetch_web_developer_token,
    normalize_bearer_token,
)
from app.services.matcher import MATCHER_PRESETS, MatcherConfig
from app.services.netease import NetEaseClient, NetEaseError
from app.services.notifier import Notifier
from app.services.scheduler import SyncScheduler
from app.services.sync_engine import SyncEngine

logging.basicConfig(
    level=getattr(logging, settings.log_level, logging.INFO),
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).resolve().parent / "static"

db = Database(settings)
auth_manager = AuthManager(settings)
notifier = Notifier(db)
sync_engine = SyncEngine(db, notifier)
sync_scheduler = SyncScheduler(db, sync_engine)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    sync_scheduler.start()
    yield
    sync_scheduler.shutdown()
    db.close()


app = FastAPI(title="CloudPulse — NetEase → Apple Music Sync", version=__version__, lifespan=lifespan)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


# ---------- Pydantic Schemas ----------


class LoginRequest(BaseModel):
    password: str


class NetEaseCookieRequest(BaseModel):
    cookie: str


class AppleCredentialsRequest(BaseModel):
    media_user_token: str = ""
    developer_token: str = ""
    storefront: str = "cn"


class TaskCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    source_type: str = Field(..., pattern="^(heartbeat|daily_recommend|personal_radar|liked|playlist)$")
    source_playlist_id: str = ""
    source_playlist_name: str = ""
    heartbeat_count: int = Field(default=40, ge=10, le=100)
    heartbeat_seed_song_id: str = ""
    target_playlist_id: str = ""
    target_playlist_name: str = Field(..., min_length=1, max_length=120)
    update_mode: str = Field(default="replace", pattern="^(replace|incremental|append_only|daily_archive)$")
    sync_delete: bool = False
    archive_retention_days: int = Field(default=7, ge=1, le=365)
    playlist_description_template: str = Field(default="", max_length=300)
    enabled: bool = True


class TaskUpdateRequest(BaseModel):
    name: Optional[str] = None
    source_type: Optional[str] = None
    source_playlist_id: Optional[str] = None
    source_playlist_name: Optional[str] = None
    heartbeat_count: Optional[int] = Field(default=None, ge=10, le=100)
    heartbeat_seed_song_id: Optional[str] = None
    target_playlist_id: Optional[str] = None
    target_playlist_name: Optional[str] = None
    update_mode: Optional[str] = None
    sync_delete: Optional[bool] = None
    archive_retention_days: Optional[int] = Field(default=None, ge=1, le=365)
    playlist_description_template: Optional[str] = Field(default=None, max_length=300)
    enabled: Optional[bool] = None


class BindMatchRequest(BaseModel):
    apple_song_id: str
    apple_title: str
    apple_artist: str
    apple_album: str = ""
    apple_duration_ms: int = 0
    apple_artwork_url: str = ""


class SettingsUpdateRequest(BaseModel):
    schedule_enabled: Optional[bool] = None
    schedule_time: Optional[str] = None
    schedule_timezone: Optional[str] = None
    netease_api_base_url: Optional[str] = None
    notify_bark_url: Optional[str] = None
    notify_webhook_url: Optional[str] = None
    notify_channels: Optional[List[Dict[str, Any]]] = None
    notify_on_success: Optional[bool] = None
    notify_on_error: Optional[bool] = None
    ui_theme: Optional[str] = None
    ui_color_mode: Optional[str] = None
    matcher_config: Optional[Dict[str, Any]] = None


class ConfigImportRequest(BaseModel):
    backup: Dict[str, Any]
    replace_tasks: bool = False


# ---------- Frontend & Health ----------


@app.middleware("http")
async def disable_static_stale_cache(request, call_next):
    response = await call_next(request)
    path = request.url.path
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/", include_in_schema=False)
async def serve_index() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "index.html"))


@app.get("/favicon.ico", include_in_schema=False)
async def serve_favicon() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "icons" / "cloudpulse-icon-on-light.png"), media_type="image/png")


@app.get("/apple-touch-icon.png", include_in_schema=False)
async def serve_apple_touch_icon() -> FileResponse:
    return FileResponse(str(STATIC_DIR / "icons" / "cloudpulse-icon-on-light.png"), media_type="image/png")


@app.get("/health")
async def health() -> Dict[str, Any]:
    return {"status": "ok", "version": __version__}


# ---------- Auth ----------


@app.get("/api/auth/status")
async def auth_status(request_cookie: Optional[str] = Depends(lambda: None)) -> Dict[str, Any]:
    return {"password_enabled": auth_manager.enabled}


@app.post("/api/auth/login")
async def auth_login(payload: LoginRequest, response: Response) -> Dict[str, Any]:
    if not auth_manager.verify_password(payload.password):
        raise HTTPException(status_code=401, detail="访问密码错误")
    auth_manager.set_session_cookie(response)
    return {"ok": True}


@app.post("/api/auth/logout")
async def auth_logout(response: Response) -> Dict[str, Any]:
    auth_manager.clear_session_cookie(response)
    return {"ok": True}


# ---------- Dashboard ----------


@app.get("/api/progress", dependencies=[Depends(auth_manager.require_auth)])
async def get_progress() -> Dict[str, Any]:
    return sync_engine.get_live_progress()


@app.get("/api/dashboard", dependencies=[Depends(auth_manager.require_auth)])
async def get_dashboard() -> Dict[str, Any]:
    storefront = db.get_setting("apple_storefront", "cn") or "cn"
    ne_profile = db.get_setting_json("netease_profile", {}) or {}
    ne_connected = bool(db.get_setting("netease_cookie", ""))
    apple_mut_val = db.get_setting("apple_media_user_token", "")
    apple_mut = bool(apple_mut_val)
    apple_mut_masked = (
        f"{apple_mut_val[:4]}••••{apple_mut_val[-4:]}"
        if len(apple_mut_val) >= 10
        else ("••••••" if apple_mut else "")
    )
    apple_dev_manual = bool(db.get_setting("apple_developer_token", ""))
    apple_dev_cached = bool(db.get_setting("apple_cached_developer_token", ""))

    return {
        "version": __version__,
        "netease": {
            "connected": ne_connected,
            "profile": ne_profile if ne_connected else None,
        },
        "apple": {
            "connected": apple_mut,
            "media_user_token_masked": apple_mut_masked,
            "has_developer_token": apple_dev_manual or apple_dev_cached,
            "developer_token_mode": "manual" if apple_dev_manual else ("auto" if apple_dev_cached else "unset"),
            "storefront": storefront,
            "verified_info": db.get_setting_json("apple_verified_info", None),
        },
        "scheduler": {
            "enabled": db.get_setting_bool("schedule_enabled", True),
            "time": db.get_setting("schedule_time", settings.default_sync_time),
            "timezone": db.get_setting("schedule_timezone", settings.timezone),
            "next_run": sync_scheduler.next_run_iso(),
        },
        "matches": {
            **db.count_track_matches(storefront, active_tasks_only=True),
            "cache_total": db.count_track_matches(storefront)["total"],
        },
        "tasks": db.list_tasks(),
        "recent_runs": db.list_sync_runs(limit=12),
        "ui": {
            "theme": db.get_setting("ui_theme", "soft-expressive"),
            "color_mode": db.get_setting("ui_color_mode", "auto"),
        },
    }


# ---------- NetEase ----------


@app.post("/api/netease/qr/create", dependencies=[Depends(auth_manager.require_auth)])
async def netease_qr_create() -> Dict[str, Any]:
    client = sync_engine.build_netease_client()
    try:
        return await client.create_qr_login()
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.get("/api/netease/qr/check", dependencies=[Depends(auth_manager.require_auth)])
async def netease_qr_check(unikey: str = Query(..., min_length=4)) -> Dict[str, Any]:
    client = sync_engine.build_netease_client()
    try:
        res = await client.check_qr_login(unikey)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if res.get("code") == 803 and res.get("cookie"):
        db.set_setting("netease_cookie", res["cookie"], encrypted=True)
        authed_client = sync_engine.build_netease_client()
        try:
            profile = await authed_client.get_account_profile()
            if profile.get("authenticated") and profile.get("uid"):
                playlists = await authed_client.get_user_playlists(profile["uid"], limit=30)
                liked = next((p for p in playlists if p.get("is_liked")), None)
                if liked:
                    profile["liked_playlist_id"] = liked["id"]
                    profile["liked_playlist_name"] = liked["name"]
                db.set_setting_json("netease_profile", profile)
                res["profile"] = profile
        except Exception as exc:
            logger.warning("Fetched QR cookie but profile lookup failed: %s", exc)
    return res


@app.post("/api/netease/cookie", dependencies=[Depends(auth_manager.require_auth)])
async def netease_save_cookie(payload: NetEaseCookieRequest) -> Dict[str, Any]:
    raw_cookie = payload.cookie.strip()
    if not raw_cookie:
        raise HTTPException(status_code=400, detail="Cookie 不能为空")
    if "MUSIC_U=" not in raw_cookie:
        raw_cookie = f"MUSIC_U={raw_cookie}"

    external = db.get_setting("netease_api_base_url", "") or settings.netease_api_base_url
    client = NetEaseClient(cookie=raw_cookie, external_api_base=external)
    try:
        profile = await client.get_account_profile()
    except NetEaseError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"验证网易云 Cookie 失败：{exc}") from exc

    if not profile.get("authenticated"):
        raise HTTPException(status_code=400, detail="Cookie 无效或已过期，未能识别登录账号")

    try:
        playlists = await client.get_user_playlists(profile["uid"], limit=30)
        liked = next((p for p in playlists if p.get("is_liked")), None)
        if liked:
            profile["liked_playlist_id"] = liked["id"]
            profile["liked_playlist_name"] = liked["name"]
    except Exception as exc:
        logger.debug("Optional liked playlist lookup failed: %s", exc)

    db.set_setting("netease_cookie", raw_cookie, encrypted=True)
    db.set_setting_json("netease_profile", profile)
    return {"ok": True, "profile": profile}


@app.post("/api/netease/logout", dependencies=[Depends(auth_manager.require_auth)])
async def netease_logout() -> Dict[str, Any]:
    db.delete_setting("netease_cookie")
    db.delete_setting("netease_profile")
    return {"ok": True}


@app.get("/api/netease/playlists", dependencies=[Depends(auth_manager.require_auth)])
async def netease_playlists() -> Dict[str, Any]:
    client = sync_engine.build_netease_client()
    if not client.has_music_u:
        raise HTTPException(status_code=400, detail="请先登录网易云音乐")
    profile = db.get_setting_json("netease_profile", {}) or {}
    uid = str(profile.get("uid") or "")
    try:
        if not uid:
            profile = await client.get_account_profile()
            if not profile.get("authenticated"):
                raise HTTPException(status_code=400, detail="网易云登录态已过期，请重新扫码")
            uid = str(profile["uid"])
            db.set_setting_json("netease_profile", profile)
        playlists = await client.get_user_playlists(uid)
        radar = next((p for p in playlists if p.get("is_radar")), None)
        if not radar:
            radar = await client.find_personal_radar_playlist(uid)
        return {"playlists": playlists, "radar": radar}
    except NetEaseError as exc:
        raise HTTPException(status_code=400 if exc.auth_expired else 502, detail=str(exc)) from exc


# ---------- Apple Music ----------


@app.post("/api/apple/credentials", dependencies=[Depends(auth_manager.require_auth)])
async def apple_save_credentials(payload: AppleCredentialsRequest) -> Dict[str, Any]:
    sf = (payload.storefront or "cn").strip().lower()
    if not re.fullmatch(r"[a-z]{2}", sf):
        raise HTTPException(status_code=400, detail="地区码必须是两位小写字母（如 cn、us、jp、hk、tw）")

    db.set_setting("apple_storefront", sf)
    if payload.media_user_token.strip():
        db.set_setting("apple_media_user_token", payload.media_user_token.strip(), encrypted=True)
    if payload.developer_token is not None:
        cleaned_dev = normalize_bearer_token(payload.developer_token)
        if cleaned_dev:
            db.set_setting("apple_developer_token", cleaned_dev, encrypted=True)
        elif payload.developer_token == "":
            # Allow clearing manual override back to auto-fetch mode
            db.delete_setting("apple_developer_token")

    return {"ok": True, "storefront": sf}


@app.post("/api/apple/verify", dependencies=[Depends(auth_manager.require_auth)])
async def apple_verify() -> Dict[str, Any]:
    # Force-refresh developer token if no manual override is set
    if not db.get_setting("apple_developer_token", ""):
        try:
            fresh = await fetch_web_developer_token()
            db.set_setting("apple_cached_developer_token", fresh, encrypted=True)
        except Exception as exc:
            logger.warning("Auto developer token refresh failed during verify: %s", exc)

    client = await sync_engine.build_apple_client(ensure_dev_token=True)
    try:
        info = await client.verify_credentials()
        if info.get("detected_storefront"):
            db.set_setting("apple_storefront", info["detected_storefront"])
        db.set_setting_json("apple_verified_info", info)
        return info
    except AppleMusicError as exc:
        raise HTTPException(status_code=400 if exc.auth_expired else 502, detail=str(exc)) from exc


@app.post("/api/apple/logout", dependencies=[Depends(auth_manager.require_auth)])
async def apple_logout() -> Dict[str, Any]:
    db.delete_setting("apple_media_user_token")
    db.delete_setting("apple_developer_token")
    db.delete_setting("apple_verified_info")
    return {"ok": True}


@app.get("/api/apple/playlists", dependencies=[Depends(auth_manager.require_auth)])
async def apple_playlists() -> Dict[str, Any]:
    client = await sync_engine.build_apple_client(ensure_dev_token=True)
    if not client.has_user_credentials:
        raise HTTPException(status_code=400, detail="请先配置 Apple Music Media-User-Token")
    try:
        playlists = await client.list_library_playlists()
        return {"playlists": playlists}
    except AppleMusicError as exc:
        raise HTTPException(status_code=400 if exc.auth_expired else 502, detail=str(exc)) from exc


@app.get("/api/apple/search", dependencies=[Depends(auth_manager.require_auth)])
async def apple_search(q: str = Query(..., min_length=1), limit: int = Query(default=12, ge=1, le=25)) -> Dict[str, Any]:
    client = await sync_engine.build_apple_client(ensure_dev_token=True)
    try:
        results = await client.search_catalog(q, limit=limit)
    except AppleMusicError as exc:
        status = 429 if exc.rate_limited else (400 if exc.auth_expired else 502)
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return {"results": [r.to_dict() for r in results], "storefront": client.storefront}


# ---------- Sync Tasks ----------


@app.get("/api/tasks", dependencies=[Depends(auth_manager.require_auth)])
async def list_tasks() -> Dict[str, Any]:
    return {"tasks": db.list_tasks()}


@app.post("/api/tasks", dependencies=[Depends(auth_manager.require_auth)])
async def create_task(payload: TaskCreateRequest) -> Dict[str, Any]:
    task = db.create_task(payload.model_dump())
    return {"task": task}


@app.post("/api/tasks/bootstrap", dependencies=[Depends(auth_manager.require_auth)])
async def bootstrap_preset_tasks() -> Dict[str, Any]:
    """One-click creation of standard NetEase personalized sync tasks."""
    existing = db.list_tasks()
    existing_types = {(t["source_type"], t.get("source_playlist_id") or "") for t in existing}
    profile = db.get_setting_json("netease_profile", {}) or {}
    liked_id = str(profile.get("liked_playlist_id") or "")

    presets = [
        {
            "name": "网易云 · 心动模式",
            "source_type": "heartbeat",
            "source_playlist_id": liked_id,
            "source_playlist_name": profile.get("liked_playlist_name") or "我喜欢的音乐",
            "heartbeat_count": 40,
            "target_playlist_name": "网易云 · 心动模式",
            "update_mode": "replace",
            "enabled": True,
        },
        {
            "name": "网易云 · 每日推荐",
            "source_type": "daily_recommend",
            "target_playlist_name": "网易云 · 每日推荐",
            "update_mode": "replace",
            "enabled": True,
        },
        {
            "name": "网易云 · 私人雷达",
            "source_type": "personal_radar",
            "target_playlist_name": "网易云 · 私人雷达",
            "update_mode": "replace",
            "enabled": True,
        },
        {
            "name": "网易云 · 我喜欢的音乐",
            "source_type": "liked",
            "source_playlist_id": liked_id,
            "source_playlist_name": profile.get("liked_playlist_name") or "我喜欢的音乐",
            "target_playlist_name": "网易云 · 我喜欢的音乐",
            "update_mode": "incremental",
            "sync_delete": False,
            "enabled": True,
        },
    ]
    created: List[Dict[str, Any]] = []
    for preset in presets:
        key = (preset["source_type"], preset.get("source_playlist_id", ""))
        if any(t["source_type"] == preset["source_type"] for t in existing) or key in existing_types:
            continue
        created.append(db.create_task(preset))
    return {"created": created, "tasks": db.list_tasks()}


@app.put("/api/tasks/{task_id}", dependencies=[Depends(auth_manager.require_auth)])
async def update_task(task_id: int, payload: TaskUpdateRequest) -> Dict[str, Any]:
    updates = {k: v for k, v in payload.model_dump().items() if v is not None}
    task = db.update_task(task_id, updates)
    if not task:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"task": task}


@app.delete("/api/tasks/{task_id}", dependencies=[Depends(auth_manager.require_auth)])
async def delete_task(task_id: int) -> Dict[str, Any]:
    if not db.delete_task(task_id):
        raise HTTPException(status_code=404, detail="任务不存在")
    return {"ok": True}


@app.post("/api/tasks/{task_id}/run", dependencies=[Depends(auth_manager.require_auth)])
async def run_task_now(task_id: int, dry_run: bool = Query(default=False)) -> Dict[str, Any]:
    try:
        run = await sync_engine.run_task(task_id, trigger_type="manual", dry_run=dry_run)
        return {"run": run}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/tasks/run-all", dependencies=[Depends(auth_manager.require_auth)])
async def run_all_tasks_now(dry_run: bool = Query(default=False)) -> Dict[str, Any]:
    runs = await sync_engine.run_all_enabled(trigger_type="manual", dry_run=dry_run)
    return {"runs": runs}


# ---------- Match Review Queue & Cache ----------


@app.get("/api/matches", dependencies=[Depends(auth_manager.require_auth)])
async def list_matches(
    status: str = Query(default="pending"),
    q: str = Query(default=""),
    task_id: Optional[int] = Query(default=None),
    scope: str = Query(default="active", pattern="^(active|archive)$"),
    limit: int = Query(default=100, ge=1, le=300),
    offset: int = Query(default=0, ge=0),
) -> Dict[str, Any]:
    storefront = db.get_setting("apple_storefront", "cn") or "cn"
    active_only = task_id is None and scope == "active"
    items = db.list_track_matches(
        storefront=storefront,
        status=status,
        search=q,
        task_id=task_id,
        active_tasks_only=active_only,
        limit=limit,
        offset=offset,
    )
    counts = db.count_track_matches(storefront, task_id=task_id, active_tasks_only=active_only)
    return {
        "items": items,
        "counts": counts,
        "storefront": storefront,
        "task_id": task_id,
        "scope": scope,
    }


@app.post("/api/matches/rematch-batch", dependencies=[Depends(auth_manager.require_auth)])
async def rematch_batch_api(
    scope: str = Query(default="pending", pattern="^(pending|all)$"),
    task_id: Optional[int] = Query(default=None),
) -> Dict[str, Any]:
    try:
        return await sync_engine.rematch_batch(scope=scope, task_id=task_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@app.post("/api/matches/{netease_song_id}/bind", dependencies=[Depends(auth_manager.require_auth)])
async def bind_match(netease_song_id: str, payload: BindMatchRequest) -> Dict[str, Any]:
    storefront = db.get_setting("apple_storefront", "cn") or "cn"
    existing = db.get_track_match(netease_song_id, storefront)
    if not existing:
        raise HTTPException(status_code=404, detail="未找到该歌曲的匹配记录")
    updated = db.upsert_track_match(
        {
            **existing,
            "apple_song_id": payload.apple_song_id.strip(),
            "apple_title": payload.apple_title.strip(),
            "apple_artist": payload.apple_artist.strip(),
            "apple_album": payload.apple_album.strip(),
            "apple_duration_ms": payload.apple_duration_ms,
            "apple_artwork_url": payload.apple_artwork_url.strip(),
            "score": 100,
            "status": "manual",
            "reason": "人工手动绑定（永久生效）",
            "manual_override": True,
        }
    )
    return {"match": updated}


@app.post("/api/matches/{netease_song_id}/ignore", dependencies=[Depends(auth_manager.require_auth)])
async def ignore_match(netease_song_id: str) -> Dict[str, Any]:
    storefront = db.get_setting("apple_storefront", "cn") or "cn"
    existing = db.get_track_match(netease_song_id, storefront)
    if not existing:
        raise HTTPException(status_code=404, detail="未找到该歌曲的匹配记录")
    updated = db.upsert_track_match(
        {
            **existing,
            "apple_song_id": "",
            "status": "ignored",
            "reason": "已人工标记忽略（不再同步）",
            "manual_override": True,
        }
    )
    return {"match": updated}


@app.post("/api/matches/{netease_song_id}/rematch", dependencies=[Depends(auth_manager.require_auth)])
async def rematch_song(netease_song_id: str) -> Dict[str, Any]:
    updated = await sync_engine.rematch_single_song(netease_song_id)
    if not updated:
        raise HTTPException(status_code=404, detail="未找到该歌曲的匹配记录")
    return {"match": updated}


@app.delete("/api/matches/{netease_song_id}", dependencies=[Depends(auth_manager.require_auth)])
async def delete_match(netease_song_id: str) -> Dict[str, Any]:
    storefront = db.get_setting("apple_storefront", "cn") or "cn"
    if not db.delete_track_match(netease_song_id, storefront):
        raise HTTPException(status_code=404, detail="记录不存在")
    return {"ok": True}


# ---------- Sync Runs ----------


@app.get("/api/runs", dependencies=[Depends(auth_manager.require_auth)])
async def list_runs(limit: int = Query(default=40, ge=1, le=200), task_id: Optional[int] = None) -> Dict[str, Any]:
    return {"runs": db.list_sync_runs(limit=limit, task_id=task_id)}


@app.get("/api/runs/{run_id}", dependencies=[Depends(auth_manager.require_auth)])
async def get_run(run_id: int) -> Dict[str, Any]:
    run = db.get_sync_run(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="日志记录不存在")
    return {"run": run}


@app.delete("/api/runs", dependencies=[Depends(auth_manager.require_auth)])
async def clear_runs() -> Dict[str, Any]:
    deleted = db.clear_sync_runs()
    return {"ok": True, "deleted": deleted}


# ---------- Settings ----------


@app.get("/api/settings", dependencies=[Depends(auth_manager.require_auth)])
async def get_settings_api() -> Dict[str, Any]:
    channels = notifier.get_channels()
    return {
        "schedule_enabled": db.get_setting_bool("schedule_enabled", True),
        "schedule_time": db.get_setting("schedule_time", settings.default_sync_time),
        "schedule_timezone": db.get_setting("schedule_timezone", settings.timezone),
        "next_run": sync_scheduler.next_run_iso(),
        "netease_api_base_url": db.get_setting("netease_api_base_url", "") or settings.netease_api_base_url,
        "notify_channels": channels,
        "notify_bark_configured": any(c.get("type") == "bark" for c in channels),
        "notify_webhook_configured": any(c.get("type") == "webhook" for c in channels),
        "notify_on_success": db.get_setting_bool("notify_on_success", False),
        "notify_on_error": db.get_setting_bool("notify_on_error", True),
        "ui_theme": db.get_setting("ui_theme", "soft-expressive"),
        "ui_color_mode": db.get_setting("ui_color_mode", "auto"),
        "matcher_config": sync_engine.get_matcher_config().to_dict(),
        "matcher_presets": MATCHER_PRESETS,
    }


@app.put("/api/settings", dependencies=[Depends(auth_manager.require_auth)])
async def update_settings_api(payload: SettingsUpdateRequest) -> Dict[str, Any]:
    schedule_changed = False
    if payload.schedule_enabled is not None:
        db.set_setting("schedule_enabled", "true" if payload.schedule_enabled else "false")
        schedule_changed = True
    if payload.schedule_time is not None:
        if not re.fullmatch(r"\d{2}:\d{2}", payload.schedule_time.strip()):
            raise HTTPException(status_code=400, detail="时间格式必须为 HH:MM（例如 07:00）")
        db.set_setting("schedule_time", payload.schedule_time.strip())
        schedule_changed = True
    if payload.schedule_timezone is not None:
        db.set_setting("schedule_timezone", payload.schedule_timezone.strip() or "Asia/Shanghai")
        schedule_changed = True
    if payload.netease_api_base_url is not None:
        db.set_setting("netease_api_base_url", payload.netease_api_base_url.strip().rstrip("/"))
    if payload.notify_channels is not None:
        notifier.save_channels(payload.notify_channels)
    else:
        if payload.notify_bark_url is not None:
            db.set_setting("notify_bark_url", payload.notify_bark_url.strip(), encrypted=True)
        if payload.notify_webhook_url is not None:
            db.set_setting("notify_webhook_url", payload.notify_webhook_url.strip(), encrypted=True)
    if payload.notify_on_success is not None:
        db.set_setting("notify_on_success", "true" if payload.notify_on_success else "false")
    if payload.notify_on_error is not None:
        db.set_setting("notify_on_error", "true" if payload.notify_on_error else "false")
    if payload.ui_theme in ("soft-expressive", "apple-music"):
        db.set_setting("ui_theme", payload.ui_theme)
    if payload.ui_color_mode in ("auto", "light", "dark"):
        db.set_setting("ui_color_mode", payload.ui_color_mode)
    if payload.matcher_config is not None:
        normalized_cfg = MatcherConfig.from_dict(payload.matcher_config)
        db.set_setting_json("matcher_config", normalized_cfg.to_dict())

    if schedule_changed:
        sync_scheduler.reload()
    return await get_settings_api()


@app.post("/api/settings/test-notify", dependencies=[Depends(auth_manager.require_auth)])
async def test_notify() -> Dict[str, Any]:
    from app.services.sync_engine import format_run_notification_body

    sample_body = format_run_notification_body(
        total_tracks=4,
        review_items=[
            {"netease_title": "写给黄淮", "netease_artist": "邵帅", "reason": "标题 85% · 歌手 85% · 差 12.9s"}
        ],
        unmatched_items=[{"netease_title": "magnolia", "netease_artist": "keshi"}],
        matched_items=[
            {"netease_title": "嘘じゃない", "netease_artist": "ずっと真夜中でいいのに。", "apple_title": "Truth In Lies"},
            {"netease_title": "デート", "netease_artist": "RADWIMPS", "apple_title": "デート"},
        ],
        added_count=2,
        removed_count=0,
    )
    result = await notifier.send(
        title="CloudPulse 测试通知",
        body=sample_body,
        is_error=False,
        force=True,
    )
    if not result.get("sent"):
        raise HTTPException(status_code=400, detail="请先点击「添加推送」配置至少一个通知渠道")
    return result


_SECRET_NOTIFY_FIELDS = {"send_key", "bot_token", "webhook_url", "access_token", "secret", "password", "device_key", "key", "token"}


def _sanitize_notify_channels(channels: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    sanitized: List[Dict[str, Any]] = []
    for ch in channels:
        cfg = dict(ch.get("config") or {})
        for k in list(cfg.keys()):
            if k in _SECRET_NOTIFY_FIELDS:
                cfg[k] = ""
        sanitized.append({**ch, "config": cfg})
    return sanitized


@app.get("/api/settings/export", dependencies=[Depends(auth_manager.require_auth)])
async def export_full_config(
    include_tasks_and_matches: bool = Query(default=True),
    include_secrets: bool = Query(default=True),
) -> Dict[str, Any]:
    channels = notifier.get_channels()
    exported_settings: Dict[str, Any] = {
        "ui_theme": db.get_setting("ui_theme", "soft-expressive"),
        "ui_color_mode": db.get_setting("ui_color_mode", "auto"),
        "schedule_enabled": db.get_setting_bool("schedule_enabled", True),
        "schedule_time": db.get_setting("schedule_time", settings.default_sync_time),
        "schedule_timezone": db.get_setting("schedule_timezone", settings.timezone),
        "netease_api_base_url": db.get_setting("netease_api_base_url", ""),
        "notify_on_error": db.get_setting_bool("notify_on_error", True),
        "notify_on_success": db.get_setting_bool("notify_on_success", False),
        "notify_channels": channels if include_secrets else _sanitize_notify_channels(channels),
        "apple_storefront": db.get_setting("apple_storefront", "cn") or "cn",
        "matcher_config": sync_engine.get_matcher_config().to_dict(),
    }

    payload: Dict[str, Any] = {
        "schema": "cloudpulse_backup",
        "schema_version": 1,
        "app_version": __version__,
        "exported_at": utc_now_iso(),
        "includes_secrets": include_secrets,
        "includes_tasks_and_matches": include_tasks_and_matches,
        "settings": exported_settings,
    }

    if include_secrets:
        payload["credentials"] = {
            "netease_cookie": db.get_setting("netease_cookie", ""),
            "netease_profile": db.get_setting_json("netease_profile", None),
            "apple_media_user_token": db.get_setting("apple_media_user_token", ""),
            "apple_developer_token": db.get_setting("apple_developer_token", ""),
            "apple_verified_info": db.get_setting_json("apple_verified_info", None),
        }

    if include_tasks_and_matches:
        exported_tasks: List[Dict[str, Any]] = []
        for t in db.list_tasks():
            exported_tasks.append(
                {
                    "name": t["name"],
                    "source_type": t["source_type"],
                    "source_playlist_id": t.get("source_playlist_id") or "",
                    "source_playlist_name": t.get("source_playlist_name") or "",
                    "heartbeat_count": int(t.get("heartbeat_count") or 40),
                    "heartbeat_seed_song_id": t.get("heartbeat_seed_song_id") or "",
                    "target_playlist_id": t.get("target_playlist_id") or "",
                    "target_playlist_name": t["target_playlist_name"],
                    "update_mode": t.get("update_mode") or "replace",
                    "sync_delete": bool(t.get("sync_delete")),
                    "archive_retention_days": int(t.get("archive_retention_days") or 7),
                    "playlist_description_template": t.get("playlist_description_template") or "",
                    "enabled": bool(t.get("enabled", True)),
                    "track_ids": db.get_task_track_ids(t["id"]),
                }
            )
        payload["tasks"] = exported_tasks
        payload["track_matches"] = db.list_all_track_matches()

    return payload


@app.post("/api/settings/import", dependencies=[Depends(auth_manager.require_auth)])
async def import_full_config(payload: ConfigImportRequest) -> Dict[str, Any]:
    data = payload.backup
    if not isinstance(data, dict) or data.get("schema") != "cloudpulse_backup":
        raise HTTPException(status_code=400, detail="无效的配置文件格式（缺少 cloudpulse_backup 标识）")

    imported_summary = {
        "settings_restored": False,
        "credentials_restored": False,
        "tasks_imported": 0,
        "matches_imported": 0,
    }

    # 1. Restore settings
    cfg_set = data.get("settings")
    schedule_changed = False
    if isinstance(cfg_set, dict):
        if cfg_set.get("ui_theme") in ("soft-expressive", "apple-music"):
            db.set_setting("ui_theme", cfg_set["ui_theme"])
        if cfg_set.get("ui_color_mode") in ("auto", "light", "dark"):
            db.set_setting("ui_color_mode", cfg_set["ui_color_mode"])
        if "schedule_enabled" in cfg_set:
            db.set_setting("schedule_enabled", "true" if cfg_set["schedule_enabled"] else "false")
            schedule_changed = True
        if isinstance(cfg_set.get("schedule_time"), str) and re.fullmatch(r"\d{2}:\d{2}", cfg_set["schedule_time"].strip()):
            db.set_setting("schedule_time", cfg_set["schedule_time"].strip())
            schedule_changed = True
        if isinstance(cfg_set.get("schedule_timezone"), str) and cfg_set["schedule_timezone"].strip():
            db.set_setting("schedule_timezone", cfg_set["schedule_timezone"].strip())
            schedule_changed = True
        if "netease_api_base_url" in cfg_set:
            db.set_setting("netease_api_base_url", str(cfg_set.get("netease_api_base_url") or "").strip().rstrip("/"))
        if "notify_on_error" in cfg_set:
            db.set_setting("notify_on_error", "true" if cfg_set["notify_on_error"] else "false")
        if "notify_on_success" in cfg_set:
            db.set_setting("notify_on_success", "true" if cfg_set["notify_on_success"] else "false")
        if isinstance(cfg_set.get("notify_channels"), list):
            notifier.save_channels(cfg_set["notify_channels"])
        if isinstance(cfg_set.get("apple_storefront"), str) and re.fullmatch(r"[a-zA-Z]{2}", cfg_set["apple_storefront"].strip()):
            db.set_setting("apple_storefront", cfg_set["apple_storefront"].strip().lower())
        if isinstance(cfg_set.get("matcher_config"), dict):
            normalized_mc = MatcherConfig.from_dict(cfg_set["matcher_config"])
            db.set_setting_json("matcher_config", normalized_mc.to_dict())
        imported_summary["settings_restored"] = True

    # 2. Restore encrypted credentials if present in backup
    creds = data.get("credentials")
    if isinstance(creds, dict):
        restored_any_cred = False
        if creds.get("netease_cookie"):
            db.set_setting("netease_cookie", str(creds["netease_cookie"]).strip(), encrypted=True)
            restored_any_cred = True
        if isinstance(creds.get("netease_profile"), dict):
            db.set_setting_json("netease_profile", creds["netease_profile"])
        if creds.get("apple_media_user_token"):
            db.set_setting("apple_media_user_token", str(creds["apple_media_user_token"]).strip(), encrypted=True)
            restored_any_cred = True
        if creds.get("apple_developer_token"):
            db.set_setting("apple_developer_token", str(creds["apple_developer_token"]).strip(), encrypted=True)
            restored_any_cred = True
        if isinstance(creds.get("apple_verified_info"), dict):
            db.set_setting_json("apple_verified_info", creds["apple_verified_info"])
        imported_summary["credentials_restored"] = restored_any_cred

    # 3. Restore sync tasks
    tasks_in = data.get("tasks")
    if isinstance(tasks_in, list):
        if payload.replace_tasks:
            for old_t in db.list_tasks():
                db.delete_task(old_t["id"])
        existing_tasks = db.list_tasks()
        existing_by_key = {
            (t["source_type"], t.get("source_playlist_id") or "", t["target_playlist_name"]): t
            for t in existing_tasks
        }
        for raw_t in tasks_in:
            if not isinstance(raw_t, dict) or not raw_t.get("name") or not raw_t.get("target_playlist_name"):
                continue
            src_type = str(raw_t.get("source_type") or "playlist")
            if src_type not in ("heartbeat", "daily_recommend", "personal_radar", "liked", "playlist"):
                continue
            upd_mode = str(raw_t.get("update_mode") or "replace")
            if upd_mode not in ("replace", "incremental", "append_only", "daily_archive"):
                upd_mode = "replace"
            task_fields = {
                "name": str(raw_t["name"]).strip()[:120],
                "source_type": src_type,
                "source_playlist_id": str(raw_t.get("source_playlist_id") or "").strip(),
                "source_playlist_name": str(raw_t.get("source_playlist_name") or "").strip(),
                "heartbeat_count": max(10, min(100, int(raw_t.get("heartbeat_count") or 40))),
                "heartbeat_seed_song_id": str(raw_t.get("heartbeat_seed_song_id") or "").strip(),
                "target_playlist_id": str(raw_t.get("target_playlist_id") or "").strip(),
                "target_playlist_name": str(raw_t["target_playlist_name"]).strip()[:120],
                "update_mode": upd_mode,
                "sync_delete": bool(raw_t.get("sync_delete")),
                "archive_retention_days": max(1, min(365, int(raw_t.get("archive_retention_days") or 7))),
                "playlist_description_template": str(raw_t.get("playlist_description_template") or "").strip()[:300],
                "enabled": bool(raw_t.get("enabled", True)),
            }
            key = (task_fields["source_type"], task_fields["source_playlist_id"], task_fields["target_playlist_name"])
            if key in existing_by_key and not payload.replace_tasks:
                saved_task = db.update_task(existing_by_key[key]["id"], task_fields)
            else:
                saved_task = db.create_task(task_fields)
            if saved_task and isinstance(raw_t.get("track_ids"), list) and raw_t["track_ids"]:
                db.replace_task_tracks(saved_task["id"], [str(x) for x in raw_t["track_ids"]])
            imported_summary["tasks_imported"] += 1

    # 4. Restore track match cache (never downgrade an existing local manual override unless incoming is manual)
    matches_in = data.get("track_matches")
    if isinstance(matches_in, list):
        for raw_m in matches_in:
            if not isinstance(raw_m, dict) or not raw_m.get("netease_song_id"):
                continue
            nid = str(raw_m["netease_song_id"])
            sf = str(raw_m.get("storefront") or "cn").lower()
            existing_m = db.get_track_match(nid, sf)
            incoming_manual = bool(raw_m.get("manual_override")) or raw_m.get("status") in ("manual", "ignored")
            if existing_m and existing_m.get("manual_override") and not incoming_manual:
                continue
            db.upsert_track_match(
                {
                    "netease_song_id": nid,
                    "storefront": sf,
                    "netease_title": str(raw_m.get("netease_title") or ""),
                    "netease_artist": str(raw_m.get("netease_artist") or ""),
                    "netease_album": str(raw_m.get("netease_album") or ""),
                    "netease_duration_ms": int(raw_m.get("netease_duration_ms") or 0),
                    "netease_aliases": raw_m.get("netease_aliases") if isinstance(raw_m.get("netease_aliases"), list) else [],
                    "apple_song_id": str(raw_m.get("apple_song_id") or ""),
                    "apple_title": str(raw_m.get("apple_title") or ""),
                    "apple_artist": str(raw_m.get("apple_artist") or ""),
                    "apple_album": str(raw_m.get("apple_album") or ""),
                    "apple_duration_ms": int(raw_m.get("apple_duration_ms") or 0),
                    "apple_artwork_url": str(raw_m.get("apple_artwork_url") or ""),
                    "score": int(raw_m.get("score") or 0),
                    "status": str(raw_m.get("status") or "unmatched"),
                    "reason": str(raw_m.get("reason") or ""),
                    "candidates": raw_m.get("candidates") if isinstance(raw_m.get("candidates"), list) else [],
                    "manual_override": incoming_manual,
                }
            )
            imported_summary["matches_imported"] += 1

    if schedule_changed:
        sync_scheduler.reload()

    return {"ok": True, "summary": imported_summary, "settings": await get_settings_api()}
