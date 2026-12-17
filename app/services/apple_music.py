from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx

from app.config import settings as app_settings

logger = logging.getLogger(__name__)

# Process-wide pacer for Apple Music amp-api catalog search to avoid HTTP 429 throttling
_AMP_PACE_LOCK = asyncio.Lock()
_AMP_LAST_REQ_AT = 0.0
_AMP_COOLDOWN_UNTIL = 0.0
_AMP_MIN_INTERVAL_SEC = 0.40

APPLE_WEB_ORIGIN = "https://music.apple.com"
AMP_API_BASE = "https://amp-api.music.apple.com"
ITUNES_SEARCH_BASE = "https://itunes.apple.com/search"

DEFAULT_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

JWT_PATTERN = re.compile(r"eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}")
JS_BUNDLE_PATTERN = re.compile(r"""(?:src|href)=["']((?:https://music\.apple\.com)?/assets/index[^"']+\.js)["']""")


class AppleMusicError(Exception):
    """Raised when an Apple Music API call fails."""

    def __init__(
        self,
        message: str,
        status_code: Optional[int] = None,
        auth_expired: bool = False,
        rate_limited: bool = False,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.auth_expired = auth_expired
        self.rate_limited = rate_limited


@dataclass
class AppleTrack:
    id: str
    title: str
    artist: str
    album: str = ""
    duration_ms: int = 0
    storefront: str = "cn"
    isrc: str = ""
    artwork_url: str = ""
    url: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def normalize_bearer_token(raw: str) -> str:
    value = (raw or "").strip()
    if value.lower().startswith("bearer "):
        value = value[7:].strip()
    return value


def is_jwt_valid(token: str, min_remaining_seconds: int = 3600) -> bool:
    token = normalize_bearer_token(token)
    parts = token.split(".")
    if len(parts) != 3:
        return False
    try:
        header_b64 = parts[0] + "=" * (-len(parts[0]) % 4)
        header = json.loads(base64.urlsafe_b64decode(header_b64).decode("utf-8"))
        if header.get("alg") != "ES256":
            return False
        payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
        payload = json.loads(base64.urlsafe_b64decode(payload_b64).decode("utf-8"))
        exp = int(payload.get("exp") or 0)
        return exp > (time.time() + min_remaining_seconds)
    except Exception:
        return False


def format_artwork_url(artwork: Any, size: int = 200) -> str:
    if isinstance(artwork, dict):
        url = artwork.get("url") or ""
        return url.replace("{w}", str(size)).replace("{h}", str(size))
    if isinstance(artwork, str):
        return artwork.replace("{w}", str(size)).replace("{h}", str(size))
    return ""


async def fetch_web_developer_token() -> str:
    """Auto-extract the Apple Music Web Player ES256 developer JWT from music.apple.com."""
    headers = {"User-Agent": DEFAULT_UA, "Accept-Language": "en-US,en;q=0.9"}
    async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, trust_env=app_settings.use_system_proxy) as client:
        page = await client.get(f"{APPLE_WEB_ORIGIN}/us/browse", headers=headers)
        page.raise_for_status()
        html = page.text

        direct = JWT_PATTERN.search(html)
        if direct and is_jwt_valid(direct.group(0), min_remaining_seconds=60):
            return direct.group(0)

        bundles = JS_BUNDLE_PATTERN.findall(html)
        # Also catch generic module scripts under /assets/*.js
        if not bundles:
            bundles = re.findall(r"""src=["'](/assets/[^"']+\.js)["']""", html)

        seen = set()
        for rel in bundles[:8]:
            js_url = rel if rel.startswith("http") else f"{APPLE_WEB_ORIGIN}{rel}"
            if js_url in seen:
                continue
            seen.add(js_url)
            try:
                js_resp = await client.get(js_url, headers=headers)
                if js_resp.status_code != 200:
                    continue
                for cand in JWT_PATTERN.findall(js_resp.text):
                    if is_jwt_valid(cand, min_remaining_seconds=60):
                        return cand
            except Exception:
                continue

    raise AppleMusicError(
        "未能自动从 music.apple.com 提取 Developer Token，请在设置中手动填写 Authorization Bearer Token"
    )


class AppleMusicClient:
    """Client for Apple Music web amp-api (matching GodDancing/TransLyric-Enhanced web token approach)."""

    def __init__(
        self,
        media_user_token: str = "",
        developer_token: str = "",
        storefront: str = "cn",
    ):
        self.media_user_token = (media_user_token or "").strip()
        self.developer_token = normalize_bearer_token(developer_token)
        self.storefront = (storefront or "cn").strip().lower()

    @property
    def has_user_credentials(self) -> bool:
        return bool(self.media_user_token and self.developer_token)

    def _headers(self, include_user_token: bool = True) -> Dict[str, str]:
        headers = {
            "User-Agent": DEFAULT_UA,
            "Accept": "application/json",
            "Origin": APPLE_WEB_ORIGIN,
            "Referer": f"{APPLE_WEB_ORIGIN}/",
        }
        if self.developer_token:
            headers["Authorization"] = f"Bearer {self.developer_token}"
        if include_user_token and self.media_user_token:
            headers["Media-User-Token"] = self.media_user_token
        return headers

    async def _pace_request(self) -> None:
        global _AMP_LAST_REQ_AT, _AMP_COOLDOWN_UNTIL
        async with _AMP_PACE_LOCK:
            now = time.monotonic()
            wait_until = max(_AMP_LAST_REQ_AT + _AMP_MIN_INTERVAL_SEC, _AMP_COOLDOWN_UNTIL)
            if wait_until > now:
                await asyncio.sleep(wait_until - now)
            _AMP_LAST_REQ_AT = time.monotonic()

    async def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        include_user_token: bool = True,
        max_retries: int = 3,
    ) -> Tuple[int, Any]:
        global _AMP_COOLDOWN_UNTIL
        if not self.developer_token:
            raise AppleMusicError("缺少 Apple Music Developer Token", auth_expired=True)
        if include_user_token and not self.media_user_token:
            raise AppleMusicError("缺少 Apple Music Media-User-Token", auth_expired=True)

        url = path if path.startswith("http") else f"{AMP_API_BASE}{path}"
        headers = self._headers(include_user_token=include_user_token)
        if json_body is not None:
            headers["Content-Type"] = "application/json"

        resp: Optional[httpx.Response] = None
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, trust_env=app_settings.use_system_proxy) as client:
            for attempt in range(max_retries + 1):
                await self._pace_request()
                resp = await client.request(
                    method=method.upper(),
                    url=url,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
                if resp.status_code == 429 and attempt < max_retries:
                    retry_after = resp.headers.get("Retry-After")
                    try:
                        delay = float(retry_after) if retry_after else (2.0 * (attempt + 1))
                    except ValueError:
                        delay = 2.0 * (attempt + 1)
                    delay = min(max(delay, 1.5), 12.0)
                    logger.warning("Apple Music HTTP 429 on %s, backing off %.1fs (attempt %d/%d)", path, delay, attempt + 1, max_retries)
                    async with _AMP_PACE_LOCK:
                        _AMP_COOLDOWN_UNTIL = max(_AMP_COOLDOWN_UNTIL, time.monotonic() + delay)
                    await asyncio.sleep(delay)
                    continue
                break

        assert resp is not None
        if resp.status_code in (401, 403):
            raise AppleMusicError(
                f"Apple Music 凭据已过期或无权限 (HTTP {resp.status_code})，请重新从 music.apple.com 抓取 Media-User-Token",
                status_code=resp.status_code,
                auth_expired=True,
            )
        if resp.status_code == 429:
            raise AppleMusicError(
                "Apple Music 接口触发临时限流 (HTTP 429)，已熔断保护，请稍等几分钟再试",
                status_code=429,
                rate_limited=True,
            )
        if resp.status_code >= 400:
            detail = resp.text[:300]
            raise AppleMusicError(
                f"Apple Music 接口错误 (HTTP {resp.status_code}): {detail}",
                status_code=resp.status_code,
            )
        if resp.status_code == 204 or not resp.content:
            return resp.status_code, None
        try:
            return resp.status_code, resp.json()
        except Exception:
            return resp.status_code, resp.text

    # ---------- Verification ----------

    async def verify_credentials(self) -> Dict[str, Any]:
        _, storefront_data = await self._request("GET", "/v1/me/storefront")
        detected_storefront = self.storefront
        storefront_name = ""
        if isinstance(storefront_data, dict):
            entries = storefront_data.get("data") or []
            if entries and isinstance(entries[0], dict):
                detected_storefront = (entries[0].get("id") or self.storefront).lower()
                storefront_name = (entries[0].get("attributes") or {}).get("name") or ""

        playlists = await self.list_library_playlists(limit=10)
        return {
            "ok": True,
            "detected_storefront": detected_storefront,
            "storefront_name": storefront_name,
            "playlist_sample_count": len(playlists),
        }

    # ---------- Catalog Search (Apple amp-api + iTunes fallback) ----------

    async def search_catalog(
        self,
        term: str,
        limit: int = 15,
        storefront: Optional[str] = None,
        lang: str = "",
    ) -> List[AppleTrack]:
        sf = (storefront or self.storefront or "cn").lower()
        clean_term = (term or "").strip()
        if not clean_term:
            return []

        if self.developer_token:
            try:
                params: Dict[str, Any] = {
                    "term": clean_term,
                    "types": "songs",
                    "limit": min(max(limit, 1), 25),
                }
                if lang:
                    params["l"] = lang
                _, data = await self._request(
                    "GET",
                    f"/v1/catalog/{sf}/search",
                    params=params,
                    include_user_token=False,
                )
                songs = (((data or {}).get("results") or {}).get("songs") or {}).get("data") or []
                parsed: List[AppleTrack] = []
                for item in songs:
                    if not isinstance(item, dict):
                        continue
                    attrs = item.get("attributes") or {}
                    track_id = str(item.get("id") or "")
                    title = (attrs.get("name") or "").strip()
                    artist = (attrs.get("artistName") or "").strip()
                    if not track_id or not title or not artist:
                        continue
                    parsed.append(
                        AppleTrack(
                            id=track_id,
                            title=title,
                            artist=artist,
                            album=(attrs.get("albumName") or "").strip(),
                            duration_ms=int(attrs.get("durationInMillis") or 0),
                            storefront=sf,
                            isrc=(attrs.get("isrc") or "").strip(),
                            artwork_url=format_artwork_url(attrs.get("artwork")),
                            url=(attrs.get("url") or "").strip(),
                        )
                    )
                return parsed
            except AppleMusicError as exc:
                if exc.rate_limited:
                    raise
                if exc.auth_expired:
                    logger.warning("Apple catalog search auth error, falling back to iTunes Search: %s", exc)
                else:
                    logger.debug("Apple catalog search error for %r: %s", clean_term, exc)
            except Exception as exc:
                logger.debug("Apple catalog search unexpected error for %r: %s", clean_term, exc)

        return await self.search_itunes_fallback(clean_term, limit=limit, storefront=sf)

    async def search_itunes_fallback(
        self,
        term: str,
        limit: int = 20,
        storefront: Optional[str] = None,
    ) -> List[AppleTrack]:
        sf = (storefront or self.storefront or "cn").lower()
        encoded = quote(term.strip(), safe="")
        url = (
            f"{ITUNES_SEARCH_BASE}?term={encoded}&media=music&entity=song"
            f"&limit={min(max(limit, 1), 25)}&country={sf}"
        )
        try:
            async with httpx.AsyncClient(timeout=10.0, trust_env=app_settings.use_system_proxy) as client:
                resp = await client.get(url, headers={"Accept": "application/json", "User-Agent": DEFAULT_UA})
            if resp.status_code != 200:
                return []
            root = resp.json()
        except Exception as exc:
            logger.debug("iTunes fallback search failed for %r: %s", term, exc)
            return []

        parsed: List[AppleTrack] = []
        for item in root.get("results") or []:
            if not isinstance(item, dict) or item.get("kind") != "song":
                continue
            track_id = str(item.get("trackId") or "")
            title = (item.get("trackName") or "").strip()
            artist = (item.get("artistName") or "").strip()
            if not track_id or not title or not artist:
                continue
            parsed.append(
                AppleTrack(
                    id=track_id,
                    title=title,
                    artist=artist,
                    album=(item.get("collectionName") or "").strip(),
                    duration_ms=int(item.get("trackTimeMillis") or 0),
                    storefront=sf,
                    artwork_url=(item.get("artworkUrl100") or "").strip(),
                    url=(item.get("trackViewUrl") or "").strip(),
                )
            )
        return parsed

    # ---------- Library Playlists ----------

    async def list_library_playlists(self, limit: int = 100) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        next_path: Optional[str] = f"/v1/me/library/playlists?limit={min(limit, 100)}"
        while next_path and len(results) < 500:
            _, data = await self._request("GET", next_path)
            if not isinstance(data, dict):
                break
            for item in data.get("data") or []:
                if not isinstance(item, dict):
                    continue
                attrs = item.get("attributes") or {}
                results.append(
                    {
                        "id": str(item.get("id") or ""),
                        "name": (attrs.get("name") or "").strip(),
                        "description": ((attrs.get("description") or {}).get("standard") or "").strip(),
                        "can_edit": bool(attrs.get("canEdit", True)),
                        "date_added": attrs.get("dateAdded") or "",
                        "artwork_url": format_artwork_url(attrs.get("artwork")),
                    }
                )
            next_path = data.get("next")
            if limit <= 20:
                break
        return results

    async def create_library_playlist(
        self,
        name: str,
        description: str = "",
        catalog_song_ids: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "attributes": {
                "name": name,
                "description": description or f"CloudPulse · 同步自「{name}」",
            }
        }
        initial_ids = list(catalog_song_ids or [])
        if initial_ids:
            payload["relationships"] = {
                "tracks": {
                    "data": [{"id": str(sid), "type": "songs"} for sid in initial_ids[:50]]
                }
            }
        _, data = await self._request("POST", "/v1/me/library/playlists", json_body=payload)
        created = ((data or {}).get("data") or [{}])[0]
        playlist_id = str(created.get("id") or "")
        if not playlist_id:
            raise AppleMusicError("创建 Apple Music 播放列表失败，未返回歌单 ID")
        if len(initial_ids) > 50:
            await self.add_tracks_to_playlist(playlist_id, initial_ids[50:])
        return {
            "id": playlist_id,
            "name": ((created.get("attributes") or {}).get("name") or name),
        }

    async def get_playlist_tracks(self, playlist_id: str) -> List[Dict[str, Any]]:
        tracks: List[Dict[str, Any]] = []
        next_path: Optional[str] = f"/v1/me/library/playlists/{playlist_id}/tracks?limit=100"
        while next_path:
            try:
                _, data = await self._request("GET", next_path)
            except AppleMusicError as exc:
                # Apple returns 404 when a library playlist currently has 0 tracks
                if exc.status_code == 404:
                    return []
                raise
            if not isinstance(data, dict):
                break
            for item in data.get("data") or []:
                if not isinstance(item, dict):
                    continue
                attrs = item.get("attributes") or {}
                play_params = attrs.get("playParams") or {}
                catalog_id = str(play_params.get("catalogId") or "")
                tracks.append(
                    {
                        "library_id": str(item.get("id") or ""),
                        "type": item.get("type") or "library-songs",
                        "catalog_id": catalog_id,
                        "title": (attrs.get("name") or "").strip(),
                        "artist": (attrs.get("artistName") or "").strip(),
                        "duration_ms": int(attrs.get("durationInMillis") or 0),
                    }
                )
            next_path = data.get("next")
        return tracks

    async def add_tracks_to_playlist(self, playlist_id: str, catalog_song_ids: List[str]) -> int:
        if not catalog_song_ids:
            return 0
        added = 0
        chunk_size = 50
        for i in range(0, len(catalog_song_ids), chunk_size):
            batch = catalog_song_ids[i : i + chunk_size]
            payload = {"data": [{"id": str(sid), "type": "songs"} for sid in batch]}
            await self._request(
                "POST",
                f"/v1/me/library/playlists/{playlist_id}/tracks",
                json_body=payload,
            )
            added += len(batch)
        return added

    async def remove_tracks_from_playlist(
        self, playlist_id: str, library_tracks: List[Dict[str, Any]]
    ) -> bool:
        """Remove tracks in-place via amp-api. Returns False if Apple rejects in-place deletion."""
        if not library_tracks:
            return True
        # Apple web player deletes tracks via DELETE /v1/me/library/playlists/{id}/tracks?ids[library-songs]=...&mode=all
        # or JSON body depending on amp-api revision. Try the web-player query style first, then JSON body.
        chunk_size = 25
        for i in range(0, len(library_tracks), chunk_size):
            batch = library_tracks[i : i + chunk_size]
            ids_param = ",".join(t["library_id"] for t in batch if t.get("library_id"))
            if not ids_param:
                continue
            try:
                await self._request(
                    "DELETE",
                    f"/v1/me/library/playlists/{playlist_id}/tracks",
                    params={"ids[library-songs]": ids_param, "mode": "all"},
                )
                continue
            except AppleMusicError as exc:
                if exc.auth_expired:
                    raise
                logger.debug("Query-style DELETE failed (%s), trying JSON-body DELETE", exc)

            try:
                payload = {
                    "data": [
                        {"id": t["library_id"], "type": t.get("type") or "library-songs"}
                        for t in batch
                        if t.get("library_id")
                    ]
                }
                await self._request(
                    "DELETE",
                    f"/v1/me/library/playlists/{playlist_id}/tracks",
                    json_body=payload,
                )
            except AppleMusicError as exc:
                if exc.auth_expired:
                    raise
                logger.warning("Apple Music in-place track deletion rejected: %s", exc)
                return False
        return True

    async def update_library_playlist(
        self,
        playlist_id: str,
        name: str,
        description: str,
    ) -> bool:
        """Update an existing library playlist's name and description in-place."""
        payload: Dict[str, Any] = {
            "attributes": {
                "name": name,
                "description": description,
            }
        }
        try:
            await self._request(
                "PUT",
                f"/v1/me/library/playlists/{playlist_id}",
                json_body=payload,
            )
            return True
        except AppleMusicError as exc:
            if exc.auth_expired:
                raise
            logger.warning("Failed to update Apple Music playlist metadata (%s): %s", playlist_id, exc)
            return False

    async def delete_library_playlist(self, playlist_id: str) -> None:
        await self._request("DELETE", f"/v1/me/library/playlists/{playlist_id}")
