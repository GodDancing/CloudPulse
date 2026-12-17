from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Set, Tuple

from app.config import settings as default_settings
from app.database import Database, utc_now_iso
from app.services.apple_music import (
    AppleMusicClient,
    AppleMusicError,
    AppleTrack,
    fetch_web_developer_token,
    is_jwt_valid,
)
from app.services.matcher import MatcherConfig, TrackMatcher, decide_match, score_candidate
from app.services.netease import NetEaseClient, NetEaseError, NetEaseTrack
from app.services.notifier import Notifier

logger = logging.getLogger(__name__)


NEGATIVE_CACHE_TTL_DAYS = 7


def _is_recent_iso(iso_str: Optional[str], ttl_days: int) -> bool:
    if not iso_str:
        return False
    try:
        ts = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts) < timedelta(days=ttl_days)
    except Exception:
        return False


def _local_now(tz_name: str) -> datetime:
    try:
        from zoneinfo import ZoneInfo  # Python 3.9+

        return datetime.now(ZoneInfo(tz_name))
    except Exception:
        # Fallback to UTC+8 if tzdata is missing
        return datetime.now(timezone(timedelta(hours=8)))


DEFAULT_PLAYLIST_DESCRIPTION_TEMPLATE = (
    r"CloudPulse · 同步自「{task_name}」\n{time} · {matched}成功 {review}待核验 {unmatched}失败"
)
_DESC_VAR_PATTERN = re.compile(r"\{([a-zA-Z0-9_]+)\}")


def _local_today_str(tz_name: str) -> str:
    return _local_now(tz_name).strftime("%Y-%m-%d")


def _build_playlist_description(
    task_name: str,
    tz_name: str,
    template: str = "",
    target_name: str = "",
    stats: Optional[Dict[str, int]] = None,
) -> str:
    clean_name = (task_name or "网易云歌单").strip()
    clean_target = (target_name or clean_name).strip()
    now = _local_now(tz_name)
    st = stats or {}
    context = {
        "task_name": clean_name,
        "target_name": clean_target,
        "time": now.strftime("%Y/%m/%d %H:%M"),
        "date": now.strftime("%Y/%m/%d"),
        "matched": str(int(st.get("matched", 0))),
        "review": str(int(st.get("review", 0))),
        "unmatched": str(int(st.get("unmatched", 0))),
        "total": str(int(st.get("total", 0))),
        "ignored": str(int(st.get("ignored", 0))),
    }
    tpl = (template or "").strip() or DEFAULT_PLAYLIST_DESCRIPTION_TEMPLATE
    rendered = _DESC_VAR_PATTERN.sub(lambda m: context.get(m.group(1), m.group(0)), tpl)
    return rendered.replace("\\n", "\n")


_DIVIDER = "────────────"


def _compact_task_name(name: str) -> str:
    clean = (name or "同步任务").strip()
    for prefix in ("网易云 · ", "网易云·", "网易云"):
        if clean.startswith(prefix) and len(clean) > len(prefix):
            return clean[len(prefix) :].strip()
    return clean


def _compact_reason(reason: str) -> str:
    txt = (reason or "").strip()
    if not txt:
        return ""
    if " · " in txt and (txt.startswith("置信度中等") or txt.startswith("前两名候选")):
        parts = txt.split(" · ", 1)
        if txt.startswith("前两名候选"):
            txt = f"多候选歧义 · {parts[1]}"
        else:
            txt = parts[1]
    txt = txt.replace("时长差 ", "差 ").replace("TV/Anime 版回退完整版：", "TV回退 · ")
    return txt


def _same_title_display(left: str, right: str) -> bool:
    return "".join((left or "").lower().split()) == "".join((right or "").lower().split())


def format_run_notification_body(
    total_tracks: int,
    review_items: List[Dict[str, Any]],
    unmatched_items: List[Dict[str, Any]],
    matched_items: List[Dict[str, Any]],
    added_count: int = 0,
    removed_count: int = 0,
    max_per_group: int = 15,
) -> str:
    """Format clean mobile-first plain-text notification: Summary -> Review -> Failed -> Matched."""
    lines: List[str] = [
        f"🟡 待审核 {len(review_items)} ｜ 🔴 失败 {len(unmatched_items)} ｜ 🟢 成功 {len(matched_items)}",
        f"共 {total_tracks} 首曲目 · 新增 +{added_count} / 移除 -{removed_count}",
    ]

    if review_items:
        lines.extend(["", _DIVIDER, f"🟡 待审核（{len(review_items)}）", ""])
        for i, item in enumerate(review_items[:max_per_group], start=1):
            lines.append(f"{i}. {item.get('netease_title', '')} — {item.get('netease_artist', '')}")
            reason = _compact_reason(item.get("reason", ""))
            if reason:
                lines.append(f"   └ {reason}")
        if len(review_items) > max_per_group:
            lines.append(f"   … 其余 {len(review_items) - max_per_group} 首请前往网页端审核")

    if unmatched_items:
        lines.extend(["", _DIVIDER, f"🔴 匹配失败（{len(unmatched_items)}）", ""])
        for i, item in enumerate(unmatched_items[:max_per_group], start=1):
            lines.append(f"{i}. {item.get('netease_title', '')} — {item.get('netease_artist', '')}")
        if len(unmatched_items) > max_per_group:
            lines.append(f"   … 其余 {len(unmatched_items) - max_per_group} 首未命中")

    if matched_items:
        lines.extend(["", _DIVIDER, f"🟢 匹配成功（{len(matched_items)}）", ""])
        for i, item in enumerate(matched_items[:max_per_group], start=1):
            nt = item.get("netease_title", "")
            na = item.get("netease_artist", "")
            at = item.get("apple_title", "")
            lines.append(f"{i}. {nt} — {na}")
            if at and not _same_title_display(nt, at):
                lines.append(f"   └ → {at}")
        if len(matched_items) > max_per_group:
            lines.append(f"   … 其余 {len(matched_items) - max_per_group} 首已同步")

    return "\n".join(lines)


def format_batch_notification_body(runs: List[Dict[str, Any]], max_per_playlist: int = 10) -> str:
    """Format multi-task daily summary in clean mobile-first plain text: Summary -> Review -> Failed -> Matched, each grouped by playlist."""
    total_review = sum(int(r.get("review_tracks") or 0) for r in runs)
    total_unmatched = sum(int(r.get("unmatched_tracks") or 0) for r in runs)
    total_matched = sum(int(r.get("matched_tracks") or 0) for r in runs)
    total_tracks = sum(int(r.get("total_tracks") or 0) for r in runs)

    lines: List[str] = [
        f"🟡 待审核 {total_review} ｜ 🔴 失败 {total_unmatched} ｜ 🟢 成功 {total_matched}",
        f"共 {len(runs)} 个歌单 · {total_tracks} 首曲目",
        "",
    ]

    review_by_task: List[Tuple[str, int, List[Dict[str, Any]]]] = []
    unmatched_by_task: List[Tuple[str, int, List[Dict[str, Any]]]] = []
    matched_by_task: List[Tuple[str, int, List[Dict[str, Any]]]] = []

    for r in runs:
        tname = r.get("task_name") or "同步任务"
        short_name = _compact_task_name(tname)
        if r.get("status") == "failed":
            lines.append(f"▸ {tname}")
            lines.append(f"   ❌ 失败：{r.get('error_message') or '未知错误'}")
            continue
        rev_cnt = int(r.get("review_tracks") or 0)
        unm_cnt = int(r.get("unmatched_tracks") or 0)
        ok_cnt = int(r.get("matched_tracks") or 0)
        lines.append(f"▸ {tname}")
        lines.append(
            f"   🟡 {rev_cnt}  🔴 {unm_cnt}  🟢 {ok_cnt}（+{r.get('added_tracks', 0)}/-{r.get('removed_tracks', 0)}）"
        )
        details = r.get("details") or {}
        rev_list = details.get("review") or []
        unm_list = details.get("unmatched") or []
        ok_list = details.get("matched") or []
        if rev_list:
            review_by_task.append((short_name, rev_cnt or len(rev_list), rev_list))
        if unm_list:
            unmatched_by_task.append((short_name, unm_cnt or len(unm_list), unm_list))
        if ok_list:
            matched_by_task.append((short_name, ok_cnt or len(ok_list), ok_list))

    # 1. 待审核（最上，按歌单分组）
    if review_by_task:
        lines.extend(["", _DIVIDER, f"🟡 待审核（{total_review}）"])
        for sname, cnt, items in review_by_task:
            lines.extend(["", f"▸ {sname}（{cnt}）"])
            limit = max(max_per_playlist, 15)
            for idx, item in enumerate(items[:limit], start=1):
                lines.append(f"  {idx}. {item.get('netease_title', '')} — {item.get('netease_artist', '')}")
                reason = _compact_reason(item.get("reason", ""))
                if reason:
                    lines.append(f"     └ {reason}")
            if cnt > limit:
                lines.append(f"     … 其余 {cnt - limit} 首请前往网页端审核")

    # 2. 匹配失败（中间，按歌单分组）
    if unmatched_by_task:
        lines.extend(["", _DIVIDER, f"🔴 匹配失败（{total_unmatched}）"])
        for sname, cnt, items in unmatched_by_task:
            lines.extend(["", f"▸ {sname}（{cnt}）"])
            for idx, item in enumerate(items[:max_per_playlist], start=1):
                lines.append(f"  {idx}. {item.get('netease_title', '')} — {item.get('netease_artist', '')}")
            if cnt > max_per_playlist:
                lines.append(f"     … 其余 {cnt - max_per_playlist} 首未命中")

    # 3. 匹配成功（最下，按歌单分组）
    if matched_by_task:
        lines.extend(["", _DIVIDER, f"🟢 匹配成功（{total_matched}）"])
        for sname, cnt, items in matched_by_task:
            lines.extend(["", f"▸ {sname}（{cnt}）"])
            for idx, item in enumerate(items[:max_per_playlist], start=1):
                nt = item.get("netease_title", "")
                na = item.get("netease_artist", "")
                at = item.get("apple_title", "")
                lines.append(f"  {idx}. {nt} — {na}")
                if at and not _same_title_display(nt, at):
                    lines.append(f"     └ → {at}")
            if cnt > max_per_playlist:
                lines.append(f"     … 其余 {cnt - max_per_playlist} 首已同步")

    return "\n".join(lines)


class SyncEngine:
    """Orchestrates NetEase fetching, cached TransLyric matching, and Apple Music playlist updates."""

    def __init__(self, db: Database, notifier: Optional[Notifier] = None):
        self.db = db
        self.notifier = notifier or Notifier(db)
        self._task_locks: Dict[int, asyncio.Lock] = {}
        self._global_lock = asyncio.Lock()
        self._rematch_lock = asyncio.Lock()
        # Live progress state for active sync / dry-run / batch jobs
        self._active_jobs: Dict[str, Dict[str, Any]] = {}
        self._batch_state: Optional[Dict[str, Any]] = None

    def get_live_progress(self) -> Dict[str, Any]:
        jobs = list(self._active_jobs.values())
        batch = dict(self._batch_state) if self._batch_state else None
        return {
            "running": bool(jobs or (batch and batch.get("running"))),
            "jobs": jobs,
            "batch": batch,
        }

    def _start_job_progress(self, key: str, task_id: Optional[int], task_name: str, mode_label: str) -> None:
        self._active_jobs[key] = {
            "key": key,
            "task_id": task_id,
            "task_name": task_name,
            "mode": mode_label,
            "phase": "正在拉取网易云歌单...",
            "current": 0,
            "total": 0,
            "percent": 0,
            "matched": 0,
            "review": 0,
            "unmatched": 0,
            "current_track": "",
            "started_at": utc_now_iso(),
        }

    def _update_job_progress(self, key: str, **updates: Any) -> None:
        job = self._active_jobs.get(key)
        if not job:
            return
        job.update(updates)
        total = int(job.get("total") or 0)
        current = int(job.get("current") or 0)
        if total > 0:
            job["percent"] = min(100, int(round((current / total) * 100)))

    def _finish_job_progress(self, key: str) -> None:
        self._active_jobs.pop(key, None)

    def _get_task_lock(self, task_id: int) -> asyncio.Lock:
        if task_id not in self._task_locks:
            self._task_locks[task_id] = asyncio.Lock()
        return self._task_locks[task_id]

    def build_netease_client(self) -> NetEaseClient:
        cookie = self.db.get_setting("netease_cookie", "")
        external = self.db.get_setting("netease_api_base_url", "") or default_settings.netease_api_base_url
        return NetEaseClient(cookie=cookie, external_api_base=external)

    async def build_apple_client(self, ensure_dev_token: bool = True) -> AppleMusicClient:
        media_user_token = self.db.get_setting("apple_media_user_token", "")
        manual_dev_token = self.db.get_setting("apple_developer_token", "")
        storefront = self.db.get_setting("apple_storefront", "cn") or "cn"

        dev_token = manual_dev_token
        if not dev_token:
            cached = self.db.get_setting("apple_cached_developer_token", "")
            if cached and is_jwt_valid(cached):
                dev_token = cached
            elif ensure_dev_token:
                try:
                    dev_token = await fetch_web_developer_token()
                    self.db.set_setting("apple_cached_developer_token", dev_token, encrypted=True)
                except Exception as exc:
                    logger.warning("Failed to auto-fetch Apple Music developer token: %s", exc)
                    dev_token = cached

        return AppleMusicClient(
            media_user_token=media_user_token,
            developer_token=dev_token,
            storefront=storefront,
        )

    async def _resolve_source_tracks(
        self, task: Dict[str, Any], netease: NetEaseClient
    ) -> Tuple[List[NetEaseTrack], Dict[str, Any]]:
        source_type = task["source_type"]
        profile = self.db.get_setting_json("netease_profile", {}) or {}
        uid = str(profile.get("uid") or "")
        meta: Dict[str, Any] = {"source_type": source_type}

        if source_type == "daily_recommend":
            tracks = await netease.get_daily_recommend_songs()
            return tracks, meta

        if source_type == "heartbeat":
            pid = task.get("source_playlist_id") or str(profile.get("liked_playlist_id") or "")
            if not pid:
                if not uid:
                    acc = await netease.get_account_profile()
                    uid = str(acc.get("uid") or "")
                playlists = await netease.get_user_playlists(uid)
                liked = next((p for p in playlists if p.get("is_liked")), playlists[0] if playlists else None)
                if not liked:
                    raise NetEaseError("未找到“我喜欢的音乐”歌单，无法启动心动模式")
                pid = liked["id"]
            tracks, seed = await netease.get_heartbeat_tracks(
                liked_playlist_id=pid,
                seed_song_id=task.get("heartbeat_seed_song_id") or "",
                count=int(task.get("heartbeat_count") or 40),
            )
            if seed:
                meta["heartbeat_seed"] = f"{seed.title} - {seed.artist}"
            return tracks, meta

        if source_type == "personal_radar":
            pid = task.get("source_playlist_id") or ""
            if not pid:
                if not uid:
                    acc = await netease.get_account_profile()
                    uid = str(acc.get("uid") or "")
                radar = await netease.find_personal_radar_playlist(uid)
                if not radar:
                    raise NetEaseError("未在账号歌单中自动发现“私人雷达”，请在任务设置中手动指定歌单 ID")
                pid = radar["id"]
                self.db.update_task(task["id"], {"source_playlist_id": pid, "source_playlist_name": radar["name"]})
            tracks = await netease.get_playlist_tracks(pid)
            return tracks, meta

        # "liked" or custom "playlist"
        pid = task.get("source_playlist_id") or ""
        if source_type == "liked" and not pid:
            pid = str(profile.get("liked_playlist_id") or "")
            if not pid and uid:
                playlists = await netease.get_user_playlists(uid)
                liked = next((p for p in playlists if p.get("is_liked")), None)
                if liked:
                    pid = liked["id"]
        if not pid:
            raise NetEaseError("未配置源网易云歌单 ID")
        tracks = await netease.get_playlist_tracks(pid)
        return tracks, meta

    def get_matcher_config(self) -> MatcherConfig:
        raw = self.db.get_setting_json("matcher_config", None)
        return MatcherConfig.from_dict(raw)

    async def match_tracks_with_cache(
        self,
        tracks: List[NetEaseTrack],
        apple: AppleMusicClient,
        force_rematch_ids: Optional[Set[str]] = None,
        progress_key: Optional[str] = None,
    ) -> Tuple[List[Dict[str, Any]], bool]:
        storefront = apple.storefront
        matcher = TrackMatcher(apple, config=self.get_matcher_config())
        force_set = force_rematch_ids or set()
        results: List[Dict[str, Any]] = []
        rate_limited_hit = False
        total = len(tracks)
        matched_cnt = 0
        review_cnt = 0
        unmatched_cnt = 0

        if progress_key:
            self._update_job_progress(
                progress_key,
                phase="正在匹配 Apple Music 曲目...",
                total=total,
                current=0,
                matched=0,
                review=0,
                unmatched=0,
            )

        def record_progress(idx: int, track: NetEaseTrack, status: str) -> None:
            nonlocal matched_cnt, review_cnt, unmatched_cnt
            if status in ("matched", "manual"):
                matched_cnt += 1
            elif status == "review":
                review_cnt += 1
            elif status == "unmatched":
                unmatched_cnt += 1
            if progress_key:
                self._update_job_progress(
                    progress_key,
                    current=idx,
                    matched=matched_cnt,
                    review=review_cnt,
                    unmatched=unmatched_cnt,
                    current_track=f"{track.title} - {track.artist}",
                )

        # Sequential paced resolution preserves order and avoids triggering Apple Music HTTP 429
        for idx, track in enumerate(tracks, start=1):
            if progress_key:
                self._update_job_progress(
                    progress_key,
                    current=idx - 1,
                    current_track=f"{track.title} - {track.artist}",
                )
            cached = self.db.get_track_match(track.id, storefront)
            if cached and track.id not in force_set:
                if cached["status"] in ("manual", "matched") and cached.get("apple_song_id"):
                    results.append({"track": track, "match": cached, "from_cache": True})
                    record_progress(idx, track, cached["status"])
                    continue
                if cached["status"] == "ignored":
                    results.append({"track": track, "match": cached, "from_cache": True})
                    record_progress(idx, track, "ignored")
                    continue
                if cached["status"] == "unmatched" and _is_recent_iso(
                    cached.get("updated_at"), NEGATIVE_CACHE_TTL_DAYS
                ):
                    results.append({"track": track, "match": cached, "from_cache": True})
                    record_progress(idx, track, "unmatched")
                    continue

            if rate_limited_hit:
                # Circuit breaker open: do NOT overwrite DB cache with bogus unmatched
                fallback = cached or {
                    "netease_song_id": track.id,
                    "storefront": storefront,
                    "netease_title": track.title,
                    "netease_artist": track.artist,
                    "status": "unmatched",
                    "score": 0,
                    "reason": "因 Apple Music 临时限流 (429) 已跳过本次检索，稍后重试即可",
                    "candidates": [],
                }
                results.append({"track": track, "match": fallback, "from_cache": False})
                record_progress(idx, track, fallback.get("status", "unmatched"))
                continue

            try:
                decision = await matcher.match_track(track, storefront=storefront)
            except AppleMusicError as exc:
                if exc.rate_limited:
                    rate_limited_hit = True
                    fallback = cached or {
                        "netease_song_id": track.id,
                        "storefront": storefront,
                        "netease_title": track.title,
                        "netease_artist": track.artist,
                        "status": "unmatched",
                        "score": 0,
                        "reason": "因 Apple Music 临时限流 (429) 已熔断，未写入负缓存，稍后重试即可",
                        "candidates": [],
                    }
                    results.append({"track": track, "match": fallback, "from_cache": False})
                    record_progress(idx, track, fallback.get("status", "unmatched"))
                    continue
                raise

            best = decision.best
            saved = self.db.upsert_track_match(
                {
                    "netease_song_id": track.id,
                    "storefront": storefront,
                    "netease_title": track.title,
                    "netease_artist": track.artist,
                    "netease_album": track.album,
                    "netease_duration_ms": track.duration_ms,
                    "netease_aliases": track.aliases,
                    "apple_song_id": best.track.id if (decision.status == "matched" and best) else "",
                    "apple_title": best.track.title if best else "",
                    "apple_artist": best.track.artist if best else "",
                    "apple_album": best.track.album if best else "",
                    "apple_duration_ms": best.track.duration_ms if best else 0,
                    "apple_artwork_url": best.track.artwork_url if best else "",
                    "score": best.score if best else 0,
                    "status": decision.status,
                    "reason": decision.reason,
                    "candidates": [c.to_dict() for c in decision.candidates],
                    "manual_override": False,
                }
            )
            results.append({"track": track, "match": saved, "from_cache": False})
            record_progress(idx, track, saved["status"])

        return results, rate_limited_hit

    async def rematch_single_song(self, netease_song_id: str) -> Optional[Dict[str, Any]]:
        apple = await self.build_apple_client(ensure_dev_token=True)
        existing = self.db.get_track_match(netease_song_id, apple.storefront)
        if not existing:
            return None
        track = NetEaseTrack(
            id=str(existing["netease_song_id"]),
            title=existing["netease_title"],
            artists=[a.strip() for a in existing["netease_artist"].split("/") if a.strip()],
            artist=existing["netease_artist"],
            album=existing["netease_album"],
            duration_ms=int(existing["netease_duration_ms"] or 0),
            aliases=existing.get("netease_aliases") or [],
        )
        resolved, _ = await self.match_tracks_with_cache(
            [track], apple, force_rematch_ids={str(netease_song_id)}
        )
        return resolved[0]["match"] if resolved else None

    async def rematch_batch(self, scope: str = "pending", task_id: Optional[int] = None) -> Dict[str, Any]:
        """Re-evaluate cached tracks (all active tasks or a specific task) under current MatcherConfig."""
        if self._rematch_lock.locked():
            raise RuntimeError("已有重匹配任务正在运行中，请等待完成")

        async with self._rematch_lock:
            apple = await self.build_apple_client(ensure_dev_token=True)
            sf = apple.storefront
            cfg = self.get_matcher_config()
            status_filter = "pending" if scope == "pending" else "all"
            task_label = "全部歌单"
            if task_id is not None:
                task_obj = self.db.get_task(task_id)
                if not task_obj:
                    raise ValueError(f"同步任务 #{task_id} 不存在")
                task_label = task_obj["name"]

            rows = self.db.list_track_matches(
                storefront=sf,
                status=status_filter,
                task_id=task_id,
                active_tasks_only=(task_id is None),
                limit=300,
                offset=0,
            )
            targets = [
                r
                for r in rows
                if not r.get("manual_override") and r.get("status") not in ("manual", "ignored")
            ]

            prog_key = f"rematch:{scope}:{task_id or 'all'}"
            self._start_job_progress(prog_key, task_id, f"{task_label} · 按新参数重匹配", "重匹配")
            total = len(targets)
            self._update_job_progress(
                prog_key,
                phase="正在按新参数重算与检索...",
                total=total,
                current=0,
                matched=0,
                review=0,
                unmatched=0,
            )

            matched_cnt = 0
            review_cnt = 0
            unmatched_cnt = 0
            local_rescored = 0
            api_searched = 0
            rate_limited = False
            matcher = TrackMatcher(apple, config=cfg)

            try:
                for idx, r in enumerate(targets, start=1):
                    track = NetEaseTrack(
                        id=str(r["netease_song_id"]),
                        title=r["netease_title"],
                        artists=[a.strip() for a in r["netease_artist"].split("/") if a.strip()],
                        artist=r["netease_artist"],
                        album=r["netease_album"],
                        duration_ms=int(r["netease_duration_ms"] or 0),
                        aliases=r.get("netease_aliases") or [],
                    )
                    self._update_job_progress(
                        prog_key,
                        current=idx - 1,
                        current_track=f"{track.title} - {track.artist}",
                    )

                    # 1. Local zero-API re-score if we already have cached Apple candidates from earlier searches!
                    raw_cands = r.get("candidates") or []
                    decision = None
                    if raw_cands:
                        scored_local = []
                        for c_idx, cd in enumerate(raw_cands):
                            if not isinstance(cd, dict) or not cd.get("id"):
                                continue
                            am_track = AppleTrack(
                                id=str(cd.get("id")),
                                title=str(cd.get("title") or ""),
                                artist=str(cd.get("artist") or ""),
                                album=str(cd.get("album") or ""),
                                duration_ms=int(cd.get("duration_ms") or 0),
                                storefront=str(cd.get("storefront") or sf),
                                isrc=str(cd.get("isrc") or ""),
                                artwork_url=str(cd.get("artwork_url") or ""),
                                url=str(cd.get("url") or ""),
                            )
                            sc = score_candidate(track, am_track, result_index=c_idx, config=cfg)
                            if sc is not None:
                                scored_local.append(sc)
                        decision = decide_match(track, scored_local, config=cfg)
                        local_rescored += 1
                    else:
                        if rate_limited:
                            unmatched_cnt += 1
                            self._update_job_progress(
                                prog_key,
                                current=idx,
                                matched=matched_cnt,
                                review=review_cnt,
                                unmatched=unmatched_cnt,
                            )
                            continue
                        try:
                            decision = await matcher.match_track(track, storefront=sf)
                            api_searched += 1
                        except AppleMusicError as exc:
                            if exc.rate_limited:
                                rate_limited = True
                                unmatched_cnt += 1
                                self._update_job_progress(
                                    prog_key,
                                    current=idx,
                                    matched=matched_cnt,
                                    review=review_cnt,
                                    unmatched=unmatched_cnt,
                                )
                                continue
                            raise

                    best = decision.best
                    # Preserve original raw candidate list if local re-score filtered all of them out
                    saved_cands = [c.to_dict() for c in decision.candidates] if decision.candidates else raw_cands
                    saved = self.db.upsert_track_match(
                        {
                            "netease_song_id": track.id,
                            "storefront": sf,
                            "netease_title": track.title,
                            "netease_artist": track.artist,
                            "netease_album": track.album,
                            "netease_duration_ms": track.duration_ms,
                            "netease_aliases": track.aliases,
                            "apple_song_id": best.track.id if (decision.status == "matched" and best) else "",
                            "apple_title": best.track.title if best else "",
                            "apple_artist": best.track.artist if best else "",
                            "apple_album": best.track.album if best else "",
                            "apple_duration_ms": best.track.duration_ms if best else 0,
                            "apple_artwork_url": best.track.artwork_url if best else "",
                            "score": best.score if best else 0,
                            "status": decision.status,
                            "reason": decision.reason,
                            "candidates": saved_cands,
                            "manual_override": False,
                        }
                    )
                    if saved["status"] in ("matched", "manual"):
                        matched_cnt += 1
                    elif saved["status"] == "review":
                        review_cnt += 1
                    else:
                        unmatched_cnt += 1
                    self._update_job_progress(
                        prog_key,
                        current=idx,
                        matched=matched_cnt,
                        review=review_cnt,
                        unmatched=unmatched_cnt,
                    )
            finally:
                self._finish_job_progress(prog_key)

            counts = self.db.count_track_matches(sf, task_id=task_id, active_tasks_only=(task_id is None))
            return {
                "processed": total,
                "local_rescored": local_rescored,
                "api_searched": api_searched,
                "now_matched": matched_cnt,
                "rate_limited": rate_limited,
                "task_id": task_id,
                "task_name": task_label,
                "counts": counts,
            }

    async def run_task(
        self,
        task_id: int,
        trigger_type: str = "manual",
        dry_run: bool = False,
    ) -> Dict[str, Any]:
        task = self.db.get_task(task_id)
        if not task:
            raise ValueError(f"同步任务 #{task_id} 不存在")

        lock = self._get_task_lock(task_id)
        if lock.locked():
            raise RuntimeError(f"同步任务「{task['name']}」正在运行中，请稍候")

        async with lock:
            prog_key = f"task:{task_id}"
            mode_label = "仅匹配" if dry_run else "同步"
            self._start_job_progress(prog_key, task_id, task["name"], mode_label)
            run_id = self.db.create_sync_run(
                task_id=task_id,
                task_name=task["name"],
                trigger_type="dry_run" if dry_run else trigger_type,
            )
            try:
                netease = self.build_netease_client()
                apple = await self.build_apple_client(ensure_dev_token=True)
                if not dry_run and not apple.has_user_credentials:
                    raise AppleMusicError(
                        "尚未配置完整的 Apple Music 凭据（Media-User-Token / Developer Token），无法写入歌单",
                        auth_expired=True,
                    )

                source_tracks, source_meta = await self._resolve_source_tracks(task, netease)
                self.db.replace_task_tracks(task_id, [t.id for t in source_tracks])
                resolved, rate_limited = await self.match_tracks_with_cache(
                    source_tracks, apple, progress_key=prog_key
                )

                matched_ids: List[str] = []
                seen_apple_ids: Set[str] = set()
                matched_items: List[Dict[str, Any]] = []
                review_items: List[Dict[str, Any]] = []
                unmatched_items: List[Dict[str, Any]] = []
                ignored_count = 0

                for item in resolved:
                    tr: NetEaseTrack = item["track"]
                    m: Dict[str, Any] = item["match"]
                    st = m["status"]
                    if st in ("matched", "manual") and m.get("apple_song_id"):
                        aid = str(m["apple_song_id"])
                        if aid not in seen_apple_ids:
                            seen_apple_ids.add(aid)
                            matched_ids.append(aid)
                        matched_items.append(
                            {
                                "netease_id": tr.id,
                                "netease_title": tr.title,
                                "netease_artist": tr.artist,
                                "apple_id": aid,
                                "apple_title": m.get("apple_title", ""),
                                "apple_artist": m.get("apple_artist", ""),
                                "score": m.get("score", 0),
                                "cached": item["from_cache"],
                                "manual": st == "manual",
                            }
                        )
                    elif st == "review":
                        review_items.append(
                            {
                                "netease_id": tr.id,
                                "netease_title": tr.title,
                                "netease_artist": tr.artist,
                                "score": m.get("score", 0),
                                "reason": m.get("reason", ""),
                            }
                        )
                    elif st == "ignored":
                        ignored_count += 1
                    else:
                        unmatched_items.append(
                            {
                                "netease_id": tr.id,
                                "netease_title": tr.title,
                                "netease_artist": tr.artist,
                                "reason": m.get("reason", ""),
                            }
                        )

                added_count = 0
                removed_count = 0
                target_playlist_id = task.get("target_playlist_id") or ""
                sync_notes: List[str] = []
                if rate_limited:
                    sync_notes.append(
                        "Apple Music 目录搜索触发临时限流 (HTTP 429)，已熔断保护剩余新曲（未污染缓存），请等待几分钟后再次同步即可补齐"
                    )

                if dry_run:
                    if target_playlist_id and apple.has_user_credentials:
                        try:
                            existing = await apple.get_playlist_tracks(target_playlist_id)
                            existing_cids = {t["catalog_id"] for t in existing if t.get("catalog_id")}
                            if task["update_mode"] == "replace":
                                removed_count = len(existing)
                                added_count = len(matched_ids)
                            elif task["update_mode"] in ("incremental", "append_only"):
                                added_count = sum(1 for sid in matched_ids if sid not in existing_cids)
                                if task["update_mode"] == "incremental" and task.get("sync_delete"):
                                    removed_count = sum(1 for cid in existing_cids if cid not in seen_apple_ids)
                            else:
                                added_count = len(matched_ids)
                        except Exception as exc:
                            sync_notes.append(f"预览读取目标歌单失败：{exc}")
                    else:
                        added_count = len(matched_ids)
                    final_status = "dry_run"
                else:
                    self._update_job_progress(prog_key, phase="正在写入 Apple Music 播放列表...")
                    match_stats = {
                        "matched": len(matched_items),
                        "review": len(review_items),
                        "unmatched": len(unmatched_items),
                        "total": len(source_tracks),
                        "ignored": ignored_count,
                    }
                    added_count, removed_count, target_playlist_id, notes = await self._apply_apple_update(
                        task=task,
                        apple=apple,
                        desired_catalog_ids=matched_ids,
                        stats=match_stats,
                    )
                    sync_notes.extend(notes)
                    if target_playlist_id and target_playlist_id != (task.get("target_playlist_id") or ""):
                        if task["update_mode"] != "daily_archive":
                            self.db.update_task(task_id, {"target_playlist_id": target_playlist_id})
                    final_status = "partial" if (review_items or unmatched_items) else "success"

                summary = {
                    "total_tracks": len(source_tracks),
                    "matched_tracks": len(matched_items),
                    "added_tracks": added_count,
                    "removed_tracks": removed_count,
                    "review_tracks": len(review_items),
                    "unmatched_tracks": len(unmatched_items),
                    "ignored_tracks": ignored_count,
                    "target_playlist_id": target_playlist_id,
                    "notes": sync_notes,
                    **source_meta,
                }
                run = self.db.finish_sync_run(
                    run_id,
                    {
                        "status": final_status,
                        "total_tracks": len(source_tracks),
                        "matched_tracks": len(matched_items),
                        "added_tracks": added_count,
                        "removed_tracks": removed_count,
                        "review_tracks": len(review_items),
                        "unmatched_tracks": len(unmatched_items),
                        "details": {
                            "summary": summary,
                            "review": review_items[:100],
                            "unmatched": unmatched_items[:100],
                            "matched": matched_items[:200],
                        },
                    },
                )
                self.db.update_task(
                    task_id,
                    {
                        "last_sync_at": utc_now_iso(),
                        "last_status": final_status,
                        "last_summary": summary,
                    },
                )
                if not dry_run and trigger_type != "batch":
                    await self.notifier.send(
                        title=f"CloudPulse 同步完成：{task['name']}",
                        body=format_run_notification_body(
                            total_tracks=len(source_tracks),
                            review_items=review_items,
                            unmatched_items=unmatched_items,
                            matched_items=matched_items,
                            added_count=added_count,
                            removed_count=removed_count,
                        ),
                        is_error=False,
                    )
                return run

            except Exception as exc:
                logger.exception("Sync task #%s failed", task_id)
                err_msg = str(exc)
                auth_expired = getattr(exc, "auth_expired", False)
                run = self.db.finish_sync_run(
                    run_id,
                    {
                        "status": "failed",
                        "error_message": err_msg,
                        "details": {"auth_expired": bool(auth_expired)},
                    },
                )
                self.db.update_task(
                    task_id,
                    {
                        "last_sync_at": utc_now_iso(),
                        "last_status": "failed",
                        "last_summary": {"error": err_msg, "auth_expired": bool(auth_expired)},
                    },
                )
                if not dry_run:
                    prefix = "凭据已过期" if auth_expired else "同步失败"
                    await self.notifier.send(
                        title=f"CloudPulse {prefix}：{task['name']}",
                        body=err_msg,
                        is_error=True,
                    )
                return run
            finally:
                self._finish_job_progress(prog_key)

    async def _apply_apple_update(
        self,
        task: Dict[str, Any],
        apple: AppleMusicClient,
        desired_catalog_ids: List[str],
        stats: Optional[Dict[str, int]] = None,
    ) -> Tuple[int, int, str, List[str]]:
        mode = task.get("update_mode") or "replace"
        target_id = (task.get("target_playlist_id") or "").strip()
        target_name = task["target_playlist_name"].strip()
        notes: List[str] = []

        tz_name = self.db.get_setting("schedule_timezone", default_settings.timezone)

        if mode == "daily_archive":
            today = _local_today_str(tz_name)
            archive_name = f"{target_name} {today}"
            created = await apple.create_library_playlist(
                name=archive_name,
                description=f"CloudPulse 每日归档 ({today})",
                catalog_song_ids=desired_catalog_ids,
            )
            self.db.record_archive_playlist(task["id"], created["id"], archive_name, today)
            notes.append(f"已创建日期归档歌单「{archive_name}」")

            retention = int(task.get("archive_retention_days") or 7)
            if retention > 0:
                cutoff = (datetime.strptime(today, "%Y-%m-%d") - timedelta(days=retention)).strftime("%Y-%m-%d")
                for old in self.db.list_archive_playlists(task["id"]):
                    if old["archive_date"] < cutoff:
                        try:
                            await apple.delete_library_playlist(old["apple_playlist_id"])
                            self.db.delete_archive_playlist_record(old["id"])
                            notes.append(f"已自动清理过期归档「{old['playlist_name']}」")
                        except Exception as exc:
                            notes.append(f"清理过期归档「{old['playlist_name']}」失败：{exc}")
            return len(desired_catalog_ids), 0, created["id"], notes

        # Ensure target playlist exists for replace / incremental / append_only
        playlist_description = _build_playlist_description(
            task_name=task["name"],
            tz_name=tz_name,
            template=task.get("playlist_description_template") or "",
            target_name=target_name,
            stats=stats,
        )
        if not target_id:
            created = await apple.create_library_playlist(
                name=target_name,
                description=playlist_description,
                catalog_song_ids=desired_catalog_ids,
            )
            notes.append(f"首次同步已自动创建 Apple Music 歌单「{target_name}」")
            return len(desired_catalog_ids), 0, created["id"], notes

        existing_tracks = await apple.get_playlist_tracks(target_id)
        existing_catalog_ids = {t["catalog_id"] for t in existing_tracks if t.get("catalog_id")}
        desired_set = set(desired_catalog_ids)

        if mode == "replace":
            removed = 0
            if existing_tracks:
                deleted_ok = await apple.remove_tracks_from_playlist(target_id, existing_tracks)
                if deleted_ok:
                    removed = len(existing_tracks)
                else:
                    # Graceful fallback: recreate playlist with identical name when Apple blocks in-place delete
                    notes.append("Apple Music 当前账号拒绝原地删歌，已自动降级为重建同名歌单")
                    old_id = target_id
                    created = await apple.create_library_playlist(
                        name=target_name,
                        description=playlist_description,
                        catalog_song_ids=desired_catalog_ids,
                    )
                    try:
                        await apple.delete_library_playlist(old_id)
                    except Exception as exc:
                        notes.append(f"旧歌单 ({old_id}) 删除失败，可手动清理：{exc}")
                    return len(desired_catalog_ids), len(existing_tracks), created["id"], notes

            added = await apple.add_tracks_to_playlist(target_id, desired_catalog_ids)
            await apple.update_library_playlist(target_id, target_name, playlist_description)
            return added, removed, target_id, notes

        if mode == "append_only":
            to_add = [sid for sid in desired_catalog_ids if sid not in existing_catalog_ids]
            added = await apple.add_tracks_to_playlist(target_id, to_add)
            await apple.update_library_playlist(target_id, target_name, playlist_description)
            return added, 0, target_id, notes

        # mode == "incremental"
        to_add = [sid for sid in desired_catalog_ids if sid not in existing_catalog_ids]
        added = await apple.add_tracks_to_playlist(target_id, to_add)
        removed = 0
        if task.get("sync_delete"):
            to_remove = [
                t for t in existing_tracks if t.get("catalog_id") and t["catalog_id"] not in desired_set
            ]
            if to_remove:
                deleted_ok = await apple.remove_tracks_from_playlist(target_id, to_remove)
                if deleted_ok:
                    removed = len(to_remove)
                else:
                    notes.append("目标歌单增量删除旧曲被 Apple 拒绝，仅完成了新曲追加")
        await apple.update_library_playlist(target_id, target_name, playlist_description)
        return added, removed, target_id, notes

    async def run_all_enabled(self, trigger_type: str = "scheduled", dry_run: bool = False) -> List[Dict[str, Any]]:
        async with self._global_lock:
            tasks = [t for t in self.db.list_tasks() if t.get("enabled")]
            runs: List[Dict[str, Any]] = []
            mode_label = "仅匹配" if dry_run else "同步"
            self._batch_state = {
                "running": True,
                "mode": mode_label,
                "total_tasks": len(tasks),
                "completed_tasks": 0,
                "current_task_name": "",
                "items": [
                    {"task_id": t["id"], "task_name": t["name"], "status": "queued"}
                    for t in tasks
                ],
            }
            try:
                for idx, task in enumerate(tasks):
                    self._batch_state["current_task_name"] = task["name"]
                    self._batch_state["items"][idx]["status"] = "running"
                    run = await self.run_task(
                        task_id=task["id"],
                        trigger_type="batch" if not dry_run else "dry_run",
                        dry_run=dry_run,
                    )
                    runs.append(run)
                    self._batch_state["completed_tasks"] = idx + 1
                    self._batch_state["items"][idx]["status"] = run.get("status", "success")
                    self._batch_state["items"][idx]["matched"] = run.get("matched_tracks", 0)
                    self._batch_state["items"][idx]["total"] = run.get("total_tracks", 0)
            finally:
                self._batch_state = None

            if runs and not dry_run:
                failed = [r for r in runs if r["status"] == "failed"]
                await self.notifier.send(
                    title=f"CloudPulse 每日同步汇总（{len(runs) - len(failed)}/{len(runs)} 成功）",
                    body=format_batch_notification_body(runs),
                    is_error=bool(failed),
                )
            return runs
