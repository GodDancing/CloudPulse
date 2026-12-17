from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import random
import secrets
import string
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import httpx
import qrcode
import qrcode.image.svg
from cryptography.hazmat.primitives import padding as sym_padding
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from app.config import settings as app_settings

logger = logging.getLogger(__name__)

# Standard NetEase Cloud Music weapi / eapi constants (same protocol as NeteaseCloudMusicApi & pyncm)
WEAPI_PRESET_KEY = b"0CoJUm6Qyw8W8jud"
WEAPI_IV = b"0102030405060708"
WEAPI_RSA_MODULUS = (
    "00e0b509f6259df8642dbc35662901477df22677ec152b5ff68ace615bb7b725"
    "152b3ab17a876aea8a5aa76d2e417629ec4ee341f56135fccf695280104e0312"
    "ecbda92557c93870114af6c9d05c4f7f0c3685b7a46bee255932575cce10b424"
    "d813cfe4875d3e82047b97ddef52741d546b8e289dc6935b3ece0462db0a22b8e7"
)
WEAPI_RSA_EXPONENT = "010001"
EAPI_KEY = b"e82ckenh8dichen8"

BASE62 = string.digits + string.ascii_letters

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)


class NetEaseError(Exception):
    """Raised when a NetEase Cloud Music API call fails."""

    def __init__(self, message: str, code: Optional[int] = None, auth_expired: bool = False):
        super().__init__(message)
        self.code = code
        self.auth_expired = auth_expired


@dataclass
class NetEaseTrack:
    id: str
    title: str
    artists: List[str] = field(default_factory=list)
    artist: str = ""
    album: str = ""
    duration_ms: int = 0
    aliases: List[str] = field(default_factory=list)
    cover_url: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _aes_cbc_encrypt_b64(plaintext: bytes, key: bytes, iv: bytes) -> str:
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    cipher = Cipher(algorithms.AES(key), modes.CBC(iv))
    encryptor = cipher.encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return base64.b64encode(encrypted).decode("ascii")


def _rsa_encrypt_hex(text: str) -> str:
    reversed_bytes = text[::-1].encode("utf-8")
    m = int.from_bytes(reversed_bytes, "big")
    e = int(WEAPI_RSA_EXPONENT, 16)
    n = int(WEAPI_RSA_MODULUS, 16)
    c = pow(m, e, n)
    return format(c, "0256x")


def weapi_encrypt(payload: Dict[str, Any]) -> Dict[str, str]:
    raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    secret_key = "".join(secrets.choice(BASE62) for _ in range(16))
    first = _aes_cbc_encrypt_b64(raw, WEAPI_PRESET_KEY, WEAPI_IV).encode("utf-8")
    params = _aes_cbc_encrypt_b64(first, secret_key.encode("utf-8"), WEAPI_IV)
    enc_sec_key = _rsa_encrypt_hex(secret_key)
    return {"params": params, "encSecKey": enc_sec_key}


def eapi_encrypt(url_path: str, payload: Dict[str, Any]) -> Dict[str, str]:
    text = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    digest_src = f"nobody{url_path}use{text}md5forencrypt".encode("utf-8")
    digest = hashlib.md5(digest_src).hexdigest()
    data = f"{url_path}-36cd479b6b5-{text}-36cd479b6b5-{digest}".encode("utf-8")
    padder = sym_padding.PKCS7(128).padder()
    padded = padder.update(data) + padder.finalize()
    cipher = Cipher(algorithms.AES(EAPI_KEY), modes.ECB())
    encryptor = cipher.encryptor()
    encrypted = encryptor.update(padded) + encryptor.finalize()
    return {"params": encrypted.hex().upper()}


def parse_cookie_string(cookie_str: str) -> Dict[str, str]:
    cookies: Dict[str, str] = {}
    if not cookie_str:
        return cookies
    for part in cookie_str.replace("\n", ";").split(";"):
        part = part.strip()
        if not part or "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip()
        v = v.strip()
        if k.lower() in {"path", "domain", "expires", "max-age", "httponly", "secure", "samesite"}:
            continue
        if k:
            cookies[k] = v
    return cookies


def extract_response_cookies(resp: httpx.Response) -> Dict[str, str]:
    """Safely extract cookies even when Set-Cookie defines duplicate names across domains/paths."""
    collected: Dict[str, str] = {}
    for cookie in resp.cookies.jar:
        if cookie.name and cookie.value:
            collected[cookie.name] = cookie.value
    for raw_header in resp.headers.get_list("set-cookie"):
        first_pair = raw_header.split(";", 1)[0]
        if "=" not in first_pair:
            continue
        ck, cv = first_pair.split("=", 1)
        ck = ck.strip()
        cv = cv.strip()
        if ck and cv:
            collected[ck] = cv
    return collected


def format_cookie_string(cookies: Dict[str, str]) -> str:
    return "; ".join(f"{k}={v}" for k, v in cookies.items() if k and v)


def make_qr_svg_data_uri(content: str) -> str:
    qr = qrcode.QRCode(border=2, box_size=8)
    qr.add_data(content)
    qr.make(fit=True)
    img = qr.make_image(image_factory=qrcode.image.svg.SvgPathImage)
    buf = io.BytesIO()
    img.save(buf)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/svg+xml;base64,{b64}"


def _parse_song_dict(song: Dict[str, Any]) -> Optional[NetEaseTrack]:
    if not isinstance(song, dict):
        return None
    song_id = song.get("id")
    title = (song.get("name") or "").strip()
    if not song_id or not title:
        return None

    raw_artists = song.get("ar") or song.get("artists") or []
    artists: List[str] = []
    for entry in raw_artists:
        if isinstance(entry, dict):
            name = (entry.get("name") or "").strip()
            if name and name not in artists:
                artists.append(name)

    raw_album = song.get("al") or song.get("album") or {}
    album = (raw_album.get("name") or "").strip() if isinstance(raw_album, dict) else ""
    cover_url = (raw_album.get("picUrl") or "").strip() if isinstance(raw_album, dict) else ""

    duration_ms = int(song.get("dt") or song.get("duration") or 0)

    aliases: List[str] = []
    for field_name in ("alia", "alias", "tns", "transNames"):
        vals = song.get(field_name)
        if isinstance(vals, list):
            for v in vals:
                if isinstance(v, str) and v.strip() and v.strip() not in aliases:
                    aliases.append(v.strip())
    if isinstance(song.get("transName"), str) and song["transName"].strip():
        tn = song["transName"].strip()
        if tn not in aliases:
            aliases.append(tn)

    return NetEaseTrack(
        id=str(song_id),
        title=title,
        artists=artists,
        artist=" / ".join(artists),
        album=album,
        duration_ms=duration_ms,
        aliases=aliases,
        cover_url=cover_url,
    )


class NetEaseClient:
    """Built-in NetEase Cloud Music client with optional external NeteaseCloudMusicApi fallback."""

    def __init__(self, cookie: str = "", external_api_base: str = ""):
        self.cookie_dict = parse_cookie_string(cookie)
        if "os" not in self.cookie_dict:
            self.cookie_dict["os"] = "pc"
        if "appver" not in self.cookie_dict:
            self.cookie_dict["appver"] = "3.0.18.203152"
        self.external_api_base = (external_api_base or "").strip().rstrip("/")

    @property
    def csrf_token(self) -> str:
        return self.cookie_dict.get("__csrf", "")

    @property
    def has_music_u(self) -> bool:
        return bool(self.cookie_dict.get("MUSIC_U"))

    def _headers(self) -> Dict[str, str]:
        return {
            "User-Agent": DEFAULT_USER_AGENT,
            "Referer": "https://music.163.com/",
            "Origin": "https://music.163.com",
            "Content-Type": "application/x-www-form-urlencoded",
            "Cookie": format_cookie_string(self.cookie_dict),
        }

    async def _post_weapi(
        self, path: str, payload: Dict[str, Any], return_cookies: bool = False
    ) -> Tuple[Dict[str, Any], Dict[str, str]]:
        body_payload = dict(payload)
        body_payload["csrf_token"] = self.csrf_token
        encrypted = weapi_encrypt(body_payload)
        url = f"https://music.163.com{path}"
        if self.csrf_token:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}csrf_token={quote(self.csrf_token)}"

        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True, trust_env=app_settings.use_system_proxy) as client:
            resp = await client.post(url, data=encrypted, headers=self._headers())
        resp.raise_for_status()
        try:
            data = resp.json()
        except Exception as exc:
            raise NetEaseError(f"网易云返回非 JSON 响应 (HTTP {resp.status_code})") from exc

        collected_cookies = extract_response_cookies(resp) if return_cookies else {}
        return data, collected_cookies

    async def _get_external(self, endpoint: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        query = dict(params or {})
        if self.cookie_dict.get("MUSIC_U"):
            query["cookie"] = format_cookie_string(self.cookie_dict)
        url = f"{self.external_api_base}{endpoint}"
        async with httpx.AsyncClient(timeout=20.0, follow_redirects=True, trust_env=app_settings.use_system_proxy) as client:
            resp = await client.get(url, params=query)
        resp.raise_for_status()
        return resp.json()

    # ---------- QR Login ----------

    async def create_qr_login(self) -> Dict[str, Any]:
        if self.external_api_base:
            key_resp = await self._get_external("/login/qr/key")
            unikey = (key_resp.get("data") or {}).get("unikey") or key_resp.get("unikey") or ""
        else:
            data, _ = await self._post_weapi("/weapi/login/qrcode/unikey", {"type": 3})
            unikey = data.get("unikey") or ""
            if not unikey:
                data, _ = await self._post_weapi("/weapi/login/qrcode/unikey", {"type": 1})
                unikey = data.get("unikey") or ""
        if not unikey:
            raise NetEaseError("获取网易云登录二维码失败，请稍后重试或改用手动 Cookie 登录")
        qr_url = f"https://music.163.com/login?codekey={unikey}"
        return {
            "unikey": unikey,
            "qr_url": qr_url,
            "qr_svg": make_qr_svg_data_uri(qr_url),
        }

    async def check_qr_login(self, unikey: str) -> Dict[str, Any]:
        if self.external_api_base:
            data = await self._get_external("/login/qr/check", {"key": unikey, "noCookie": "true"})
            code = int(data.get("code", 0))
            cookie_str = data.get("cookie") or ""
            return {
                "code": code,
                "message": data.get("message") or "",
                "cookie": cookie_str,
                "nickname": data.get("nickname") or "",
                "avatar_url": data.get("avatarUrl") or "",
            }

        data, new_cookies = await self._post_weapi(
            "/weapi/login/qrcode/client/login",
            {"type": 3, "key": unikey},
            return_cookies=True,
        )
        code = int(data.get("code", 0))
        merged = dict(self.cookie_dict)
        merged.update(new_cookies)
        cookie_str = format_cookie_string(merged) if code == 803 else ""
        return {
            "code": code,
            "message": data.get("message") or "",
            "cookie": cookie_str,
            "nickname": data.get("nickname") or "",
            "avatar_url": data.get("avatarUrl") or "",
        }

    # ---------- Account & Playlists ----------

    async def get_account_profile(self) -> Dict[str, Any]:
        if not self.has_music_u:
            return {"authenticated": False}
        if self.external_api_base:
            data = await self._get_external("/user/account")
        else:
            data, _ = await self._post_weapi("/weapi/nuser/account/get", {})

        code = int(data.get("code", 0))
        if code != 200:
            raise NetEaseError(f"网易云账号状态异常 (code={code})", code=code, auth_expired=True)
        account = data.get("account") or {}
        profile = data.get("profile") or {}
        uid = account.get("id") or profile.get("userId")
        if not uid or not profile:
            return {"authenticated": False}
        return {
            "authenticated": True,
            "uid": str(uid),
            "nickname": profile.get("nickname") or "",
            "avatar_url": profile.get("avatarUrl") or "",
            "vip_type": account.get("vipType", 0),
        }

    async def get_user_playlists(self, uid: str, limit: int = 100) -> List[Dict[str, Any]]:
        if self.external_api_base:
            data = await self._get_external("/user/playlist", {"uid": uid, "limit": limit, "offset": 0})
        else:
            data, _ = await self._post_weapi(
                "/weapi/user/playlist",
                {"uid": str(uid), "limit": limit, "offset": 0, "includeVideo": True},
            )
        code = int(data.get("code", 0))
        if code != 200:
            raise NetEaseError(f"获取网易云歌单列表失败 (code={code})", code=code)

        playlists: List[Dict[str, Any]] = []
        for idx, pl in enumerate(data.get("playlist") or []):
            if not isinstance(pl, dict):
                continue
            pl_id = str(pl.get("id") or "")
            name = (pl.get("name") or "").strip()
            if not pl_id or not name:
                continue
            creator = pl.get("creator") or {}
            creator_id = str(creator.get("userId") or "")
            special_type = int(pl.get("specialType") or 0)
            is_liked = special_type == 5 or (idx == 0 and creator_id == str(uid) and "喜欢的音乐" in name)
            is_radar = "私人雷达" in name or special_type == 300
            playlists.append(
                {
                    "id": pl_id,
                    "name": name,
                    "track_count": int(pl.get("trackCount") or 0),
                    "cover_url": pl.get("coverImgUrl") or "",
                    "creator_id": creator_id,
                    "creator_name": creator.get("nickname") or "",
                    "subscribed": bool(pl.get("subscribed")),
                    "special_type": special_type,
                    "is_liked": is_liked,
                    "is_radar": is_radar,
                }
            )
        return playlists

    async def find_personal_radar_playlist(self, uid: str) -> Optional[Dict[str, Any]]:
        """Locate the user's Personal Radar playlist from user playlists or recommendations."""
        playlists = await self.get_user_playlists(uid)
        for pl in playlists:
            if pl.get("is_radar"):
                return pl

        # Fallback: check personalized / daily recommended playlists
        try:
            if self.external_api_base:
                data = await self._get_external("/recommend/resource")
                items = data.get("recommend") or []
            else:
                data, _ = await self._post_weapi("/weapi/v1/discovery/recommend/resource", {})
                items = data.get("recommend") or []
            for item in items:
                name = (item.get("name") or "").strip()
                if "私人雷达" in name or "雷达" in name:
                    return {
                        "id": str(item.get("id") or ""),
                        "name": name,
                        "track_count": int(item.get("trackCount") or 0),
                        "cover_url": item.get("picUrl") or "",
                        "is_radar": True,
                    }
        except Exception as exc:
            logger.debug("Personal radar fallback search failed: %s", exc)
        return None

    async def get_songs_by_ids(self, song_ids: List[str]) -> List[NetEaseTrack]:
        tracks: List[NetEaseTrack] = []
        if not song_ids:
            return tracks
        chunk_size = 250
        for i in range(0, len(song_ids), chunk_size):
            batch = song_ids[i : i + chunk_size]
            if self.external_api_base:
                data = await self._get_external("/song/detail", {"ids": ",".join(batch)})
            else:
                c_param = json.dumps([{"id": int(sid)} for sid in batch], separators=(",", ":"))
                data, _ = await self._post_weapi("/weapi/v3/song/detail", {"c": c_param})
            for song in data.get("songs") or []:
                parsed = _parse_song_dict(song)
                if parsed:
                    tracks.append(parsed)
        return tracks

    async def get_playlist_tracks(self, playlist_id: str) -> List[NetEaseTrack]:
        if self.external_api_base:
            data = await self._get_external("/playlist/detail", {"id": playlist_id})
        else:
            data, _ = await self._post_weapi(
                "/weapi/v6/playlist/detail",
                {"id": str(playlist_id), "n": 100000, "s": 8},
            )
        code = int(data.get("code", 0))
        if code != 200:
            auth_expired = code in (301, 401)
            raise NetEaseError(
                f"获取歌单 {playlist_id} 失败 (code={code})",
                code=code,
                auth_expired=auth_expired,
            )
        playlist = data.get("playlist") or {}
        track_ids = [str(item["id"]) for item in (playlist.get("trackIds") or []) if item.get("id")]
        raw_tracks = playlist.get("tracks") or []

        if track_ids and len(raw_tracks) < len(track_ids):
            return await self.get_songs_by_ids(track_ids)

        tracks: List[NetEaseTrack] = []
        for song in raw_tracks:
            parsed = _parse_song_dict(song)
            if parsed:
                tracks.append(parsed)
        return tracks

    async def get_daily_recommend_songs(self) -> List[NetEaseTrack]:
        if not self.has_music_u:
            raise NetEaseError("尚未登录网易云音乐，无法获取每日推荐", auth_expired=True)
        if self.external_api_base:
            data = await self._get_external("/recommend/songs")
        else:
            data, _ = await self._post_weapi("/weapi/v3/discovery/recommend/songs", {})
        code = int(data.get("code", 0))
        if code != 200:
            raise NetEaseError(
                f"获取每日推荐失败 (code={code})",
                code=code,
                auth_expired=code in (301, 401),
            )
        daily = (data.get("data") or {}).get("dailySongs") or data.get("recommend") or []
        tracks: List[NetEaseTrack] = []
        for song in daily:
            parsed = _parse_song_dict(song)
            if parsed:
                tracks.append(parsed)
        return tracks

    async def get_heartbeat_tracks(
        self,
        liked_playlist_id: str,
        seed_song_id: str = "",
        count: int = 40,
    ) -> Tuple[List[NetEaseTrack], Optional[NetEaseTrack]]:
        if not self.has_music_u:
            raise NetEaseError("尚未登录网易云音乐，无法获取心动模式歌单", auth_expired=True)

        liked_tracks = await self.get_playlist_tracks(liked_playlist_id)
        if not liked_tracks:
            raise NetEaseError("用于心动模式的歌单为空，无法选取种子歌曲")

        seed_track: Optional[NetEaseTrack] = None
        if seed_song_id:
            for t in liked_tracks:
                if t.id == str(seed_song_id):
                    seed_track = t
                    break
        if not seed_track:
            seed_track = random.choice(liked_tracks)

        if self.external_api_base:
            data = await self._get_external(
                "/playmode/intelligence/list",
                {
                    "id": seed_track.id,
                    "pid": liked_playlist_id,
                    "sid": seed_track.id,
                    "count": count,
                },
            )
        else:
            data, _ = await self._post_weapi(
                "/weapi/playmode/intelligence/list",
                {
                    "songId": seed_track.id,
                    "type": "fromPlayOne",
                    "playlistId": str(liked_playlist_id),
                    "startMusicId": seed_track.id,
                    "count": max(10, min(int(count), 100)),
                },
            )
        code = int(data.get("code", 0))
        if code != 200:
            raise NetEaseError(
                f"获取心动模式列表失败 (code={code})",
                code=code,
                auth_expired=code in (301, 401),
            )

        items = data.get("data") or []
        tracks: List[NetEaseTrack] = []
        seen_ids = set()
        # Put seed track first if not already present in response
        for entry in items:
            if not isinstance(entry, dict):
                continue
            song_info = entry.get("songInfo") or entry
            parsed = _parse_song_dict(song_info)
            if parsed and parsed.id not in seen_ids:
                seen_ids.add(parsed.id)
                tracks.append(parsed)
            if len(tracks) >= count:
                break

        if not tracks:
            raise NetEaseError("心动模式返回列表为空，请检查登录状态或更换种子歌单")
        return tracks, seed_track
