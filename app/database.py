from __future__ import annotations

import json
import os
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from cryptography.fernet import Fernet, InvalidToken

from app.config import Settings, settings as default_settings


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class SecretBox:
    """Fernet encryption backed by a 0600 key file inside DATA_DIR."""

    def __init__(self, key_path: Path):
        self.key_path = key_path
        self._fernet = Fernet(self._load_or_create_key())

    def _load_or_create_key(self) -> bytes:
        self.key_path.parent.mkdir(parents=True, exist_ok=True)
        if self.key_path.exists():
            raw = self.key_path.read_bytes().strip()
            if raw:
                return raw
        key = Fernet.generate_key()
        fd = os.open(str(self.key_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, key)
        finally:
            os.close(fd)
        return key

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        return self._fernet.encrypt(plaintext.encode("utf-8")).decode("ascii")

    def decrypt(self, ciphertext: str) -> str:
        if not ciphertext:
            return ""
        try:
            return self._fernet.decrypt(ciphertext.encode("ascii")).decode("utf-8")
        except InvalidToken:
            return ""


class Database:
    """Thread-safe SQLite store for settings, tasks, match cache, and sync logs."""

    def __init__(self, cfg: Optional[Settings] = None):
        self.cfg = cfg or default_settings
        self.cfg.data_dir.mkdir(parents=True, exist_ok=True)
        self.secrets = SecretBox(self.cfg.key_path)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(self.cfg.db_path),
            check_same_thread=False,
            timeout=30.0,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL;")
            self._conn.execute("PRAGMA foreign_keys=ON;")
            self._init_schema()
            self._seed_defaults()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL DEFAULT '',
                encrypted INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS sync_tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                source_type TEXT NOT NULL,
                source_playlist_id TEXT DEFAULT '',
                source_playlist_name TEXT DEFAULT '',
                heartbeat_count INTEGER NOT NULL DEFAULT 40,
                heartbeat_seed_song_id TEXT DEFAULT '',
                target_playlist_id TEXT DEFAULT '',
                target_playlist_name TEXT NOT NULL,
                update_mode TEXT NOT NULL DEFAULT 'replace',
                sync_delete INTEGER NOT NULL DEFAULT 0,
                archive_retention_days INTEGER NOT NULL DEFAULT 7,
                playlist_description_template TEXT NOT NULL DEFAULT '',
                enabled INTEGER NOT NULL DEFAULT 1,
                last_sync_at TEXT,
                last_status TEXT,
                last_summary TEXT,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS track_matches (
                netease_song_id TEXT NOT NULL,
                storefront TEXT NOT NULL,
                netease_title TEXT NOT NULL DEFAULT '',
                netease_artist TEXT NOT NULL DEFAULT '',
                netease_album TEXT NOT NULL DEFAULT '',
                netease_duration_ms INTEGER NOT NULL DEFAULT 0,
                netease_aliases TEXT NOT NULL DEFAULT '[]',
                apple_song_id TEXT DEFAULT '',
                apple_title TEXT DEFAULT '',
                apple_artist TEXT DEFAULT '',
                apple_album TEXT DEFAULT '',
                apple_duration_ms INTEGER NOT NULL DEFAULT 0,
                apple_artwork_url TEXT DEFAULT '',
                score INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'unmatched',
                reason TEXT DEFAULT '',
                candidates_json TEXT NOT NULL DEFAULT '[]',
                manual_override INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (netease_song_id, storefront)
            );

            CREATE INDEX IF NOT EXISTS idx_track_matches_status
                ON track_matches (storefront, status);

            CREATE TABLE IF NOT EXISTS sync_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER,
                task_name TEXT NOT NULL DEFAULT '',
                trigger_type TEXT NOT NULL DEFAULT 'manual',
                status TEXT NOT NULL DEFAULT 'running',
                total_tracks INTEGER NOT NULL DEFAULT 0,
                matched_tracks INTEGER NOT NULL DEFAULT 0,
                added_tracks INTEGER NOT NULL DEFAULT 0,
                removed_tracks INTEGER NOT NULL DEFAULT 0,
                review_tracks INTEGER NOT NULL DEFAULT 0,
                unmatched_tracks INTEGER NOT NULL DEFAULT 0,
                error_message TEXT DEFAULT '',
                details_json TEXT NOT NULL DEFAULT '{}',
                started_at TEXT NOT NULL,
                finished_at TEXT
            );

            CREATE INDEX IF NOT EXISTS idx_sync_runs_started
                ON sync_runs (started_at DESC);

            CREATE TABLE IF NOT EXISTS archive_playlists (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                task_id INTEGER NOT NULL,
                apple_playlist_id TEXT NOT NULL,
                playlist_name TEXT NOT NULL,
                archive_date TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS task_tracks (
                task_id INTEGER NOT NULL,
                netease_song_id TEXT NOT NULL,
                position INTEGER NOT NULL DEFAULT 0,
                updated_at TEXT NOT NULL,
                PRIMARY KEY (task_id, netease_song_id)
            );

            CREATE INDEX IF NOT EXISTS idx_task_tracks_task
                ON task_tracks (task_id, position);
            """
        )
        self._conn.commit()
        self._migrate_schema()
        self._backfill_task_tracks()

    def _migrate_schema(self) -> None:
        """Apply idempotent schema migrations for existing SQLite databases."""
        cols = {row["name"] for row in self._conn.execute("PRAGMA table_info(sync_tasks)").fetchall()}
        if "playlist_description_template" not in cols:
            self._conn.execute(
                "ALTER TABLE sync_tasks ADD COLUMN playlist_description_template TEXT NOT NULL DEFAULT ''"
            )
            self._conn.commit()

    def _backfill_task_tracks(self) -> None:
        """Populate task_tracks from existing latest sync_runs if empty."""
        count = self._conn.execute("SELECT COUNT(*) FROM task_tracks").fetchone()[0]
        if count > 0:
            return
        rows = self._conn.execute(
            """
            SELECT r.task_id, r.details_json
            FROM sync_runs r
            INNER JOIN (
                SELECT task_id, MAX(id) AS max_id
                FROM sync_runs
                WHERE task_id IS NOT NULL
                GROUP BY task_id
            ) latest ON r.id = latest.max_id
            """
        ).fetchall()
        now = utc_now_iso()
        for row in rows:
            task_id = row["task_id"]
            if not task_id:
                continue
            try:
                details = json.loads(row["details_json"] or "{}")
            except json.JSONDecodeError:
                continue
            song_ids: List[str] = []
            seen = set()
            for bucket in ("matched", "review", "unmatched"):
                for item in details.get(bucket) or []:
                    nid = str(item.get("netease_id") or "")
                    if nid and nid not in seen:
                        seen.add(nid)
                        song_ids.append(nid)
            for idx, nid in enumerate(song_ids):
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO task_tracks (task_id, netease_song_id, position, updated_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (int(task_id), nid, idx, now),
                )
        self._conn.commit()

    def _seed_defaults(self) -> None:
        defaults = {
            "apple_storefront": "cn",
            "schedule_enabled": "true",
            "schedule_time": self.cfg.default_sync_time or "07:00",
            "schedule_timezone": self.cfg.timezone or "Asia/Shanghai",
            "notify_on_success": "false",
            "notify_on_error": "true",
            "ui_theme": "soft-expressive",
            "ui_color_mode": "auto",
        }
        now = utc_now_iso()
        for key, value in defaults.items():
            self._conn.execute(
                "INSERT OR IGNORE INTO settings (key, value, encrypted, updated_at) VALUES (?, ?, 0, ?)",
                (key, value, now),
            )
        self._conn.commit()

    # ---------- Settings ----------

    def set_setting(self, key: str, value: str, encrypted: bool = False) -> None:
        stored = self.secrets.encrypt(value) if encrypted and value else value
        now = utc_now_iso()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO settings (key, value, encrypted, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value = excluded.value,
                    encrypted = excluded.encrypted,
                    updated_at = excluded.updated_at
                """,
                (key, stored, 1 if encrypted else 0, now),
            )
            self._conn.commit()

    def get_setting(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT value, encrypted FROM settings WHERE key = ?",
                (key,),
            ).fetchone()
        if not row:
            return default
        val = row["value"] or ""
        if row["encrypted"] and val:
            return self.secrets.decrypt(val)
        return val

    def get_setting_bool(self, key: str, default: bool = False) -> bool:
        raw = self.get_setting(key, "")
        if not raw:
            return default
        return raw.lower() in ("1", "true", "yes", "on")

    def get_setting_json(self, key: str, default: Any = None) -> Any:
        raw = self.get_setting(key, "")
        if not raw:
            return default
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            return default

    def set_setting_json(self, key: str, obj: Any, encrypted: bool = False) -> None:
        self.set_setting(key, json.dumps(obj, ensure_ascii=False), encrypted=encrypted)

    def delete_setting(self, key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM settings WHERE key = ?", (key,))
            self._conn.commit()

    # ---------- Sync Tasks ----------

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> Dict[str, Any]:
        item = dict(row)
        item["enabled"] = bool(item["enabled"])
        item["sync_delete"] = bool(item["sync_delete"])
        if item.get("last_summary"):
            try:
                item["last_summary"] = json.loads(item["last_summary"])
            except json.JSONDecodeError:
                item["last_summary"] = {}
        else:
            item["last_summary"] = None
        return item

    def list_tasks(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM sync_tasks ORDER BY id ASC"
            ).fetchall()
        return [self._row_to_task(r) for r in rows]

    def get_task(self, task_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM sync_tasks WHERE id = ?", (task_id,)
            ).fetchone()
        return self._row_to_task(row) if row else None

    def create_task(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO sync_tasks (
                    name, source_type, source_playlist_id, source_playlist_name,
                    heartbeat_count, heartbeat_seed_song_id,
                    target_playlist_id, target_playlist_name,
                    update_mode, sync_delete, archive_retention_days,
                    playlist_description_template,
                    enabled, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    payload["name"],
                    payload["source_type"],
                    payload.get("source_playlist_id", "") or "",
                    payload.get("source_playlist_name", "") or "",
                    int(payload.get("heartbeat_count", 40)),
                    payload.get("heartbeat_seed_song_id", "") or "",
                    payload.get("target_playlist_id", "") or "",
                    payload["target_playlist_name"],
                    payload.get("update_mode", "replace"),
                    1 if payload.get("sync_delete", False) else 0,
                    int(payload.get("archive_retention_days", 7)),
                    (payload.get("playlist_description_template", "") or "").strip(),
                    1 if payload.get("enabled", True) else 0,
                    now,
                    now,
                ),
            )
            self._conn.commit()
            task_id = cur.lastrowid
        return self.get_task(int(task_id))  # type: ignore[return-value]

    def update_task(self, task_id: int, updates: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        allowed = {
            "name",
            "source_type",
            "source_playlist_id",
            "source_playlist_name",
            "heartbeat_count",
            "heartbeat_seed_song_id",
            "target_playlist_id",
            "target_playlist_name",
            "update_mode",
            "sync_delete",
            "archive_retention_days",
            "playlist_description_template",
            "enabled",
            "last_sync_at",
            "last_status",
            "last_summary",
        }
        fields = []
        values: List[Any] = []
        for k, v in updates.items():
            if k not in allowed:
                continue
            if k in ("enabled", "sync_delete"):
                v = 1 if v else 0
            elif k == "last_summary" and isinstance(v, (dict, list)):
                v = json.dumps(v, ensure_ascii=False)
            fields.append(f"{k} = ?")
            values.append(v)
        if not fields:
            return self.get_task(task_id)
        fields.append("updated_at = ?")
        values.append(utc_now_iso())
        values.append(task_id)
        with self._lock:
            self._conn.execute(
                f"UPDATE sync_tasks SET {', '.join(fields)} WHERE id = ?",
                values,
            )
            self._conn.commit()
        return self.get_task(task_id)

    def delete_task(self, task_id: int) -> bool:
        with self._lock:
            self._conn.execute("DELETE FROM task_tracks WHERE task_id = ?", (task_id,))
            cur = self._conn.execute("DELETE FROM sync_tasks WHERE id = ?", (task_id,))
            self._conn.commit()
            return cur.rowcount > 0

    def replace_task_tracks(self, task_id: int, netease_song_ids: List[str]) -> None:
        now = utc_now_iso()
        with self._lock:
            self._conn.execute("DELETE FROM task_tracks WHERE task_id = ?", (int(task_id),))
            seen = set()
            pos = 0
            for raw_id in netease_song_ids:
                nid = str(raw_id)
                if not nid or nid in seen:
                    continue
                seen.add(nid)
                self._conn.execute(
                    "INSERT INTO task_tracks (task_id, netease_song_id, position, updated_at) VALUES (?, ?, ?, ?)",
                    (int(task_id), nid, pos, now),
                )
                pos += 1
            self._conn.commit()

    def get_task_track_ids(self, task_id: int) -> List[str]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT netease_song_id FROM task_tracks WHERE task_id = ? ORDER BY position ASC",
                (int(task_id),),
            ).fetchall()
        return [str(r["netease_song_id"]) for r in rows]

    def list_all_track_matches(self) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM track_matches ORDER BY updated_at DESC").fetchall()
        return [self._row_to_match(r) for r in rows]

    # ---------- Track Match Cache ----------

    @staticmethod
    def _row_to_match(row: sqlite3.Row) -> Dict[str, Any]:
        item = dict(row)
        item["manual_override"] = bool(item["manual_override"])
        try:
            item["netease_aliases"] = json.loads(item.get("netease_aliases") or "[]")
        except json.JSONDecodeError:
            item["netease_aliases"] = []
        try:
            item["candidates"] = json.loads(item.get("candidates_json") or "[]")
        except json.JSONDecodeError:
            item["candidates"] = []
        item.pop("candidates_json", None)
        return item

    def get_track_match(self, netease_song_id: str, storefront: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM track_matches WHERE netease_song_id = ? AND storefront = ?",
                (str(netease_song_id), storefront.lower()),
            ).fetchone()
        return self._row_to_match(row) if row else None

    def upsert_track_match(self, record: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        netease_id = str(record["netease_song_id"])
        storefront = str(record["storefront"]).lower()
        aliases_json = json.dumps(record.get("netease_aliases") or [], ensure_ascii=False)
        candidates_json = json.dumps(record.get("candidates") or [], ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO track_matches (
                    netease_song_id, storefront,
                    netease_title, netease_artist, netease_album, netease_duration_ms, netease_aliases,
                    apple_song_id, apple_title, apple_artist, apple_album, apple_duration_ms, apple_artwork_url,
                    score, status, reason, candidates_json, manual_override, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(netease_song_id, storefront) DO UPDATE SET
                    netease_title = excluded.netease_title,
                    netease_artist = excluded.netease_artist,
                    netease_album = excluded.netease_album,
                    netease_duration_ms = excluded.netease_duration_ms,
                    netease_aliases = excluded.netease_aliases,
                    apple_song_id = excluded.apple_song_id,
                    apple_title = excluded.apple_title,
                    apple_artist = excluded.apple_artist,
                    apple_album = excluded.apple_album,
                    apple_duration_ms = excluded.apple_duration_ms,
                    apple_artwork_url = excluded.apple_artwork_url,
                    score = excluded.score,
                    status = excluded.status,
                    reason = excluded.reason,
                    candidates_json = excluded.candidates_json,
                    manual_override = excluded.manual_override,
                    updated_at = excluded.updated_at
                """,
                (
                    netease_id,
                    storefront,
                    record.get("netease_title", ""),
                    record.get("netease_artist", ""),
                    record.get("netease_album", ""),
                    int(record.get("netease_duration_ms", 0)),
                    aliases_json,
                    str(record.get("apple_song_id") or ""),
                    record.get("apple_title", ""),
                    record.get("apple_artist", ""),
                    record.get("apple_album", ""),
                    int(record.get("apple_duration_ms", 0)),
                    record.get("apple_artwork_url", ""),
                    int(record.get("score", 0)),
                    record.get("status", "unmatched"),
                    record.get("reason", ""),
                    candidates_json,
                    1 if record.get("manual_override", False) else 0,
                    now,
                ),
            )
            self._conn.commit()
        return self.get_track_match(netease_id, storefront)  # type: ignore[return-value]

    def list_track_matches(
        self,
        storefront: str,
        status: Optional[str] = None,
        search: str = "",
        task_id: Optional[int] = None,
        active_tasks_only: bool = False,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Dict[str, Any]]:
        joins = ""
        clauses = ["tm.storefront = ?"]
        params: List[Any] = [storefront.lower()]
        if task_id is not None:
            joins = "INNER JOIN task_tracks tt ON tt.netease_song_id = tm.netease_song_id AND tt.task_id = ?"
            params = [int(task_id)] + params
        elif active_tasks_only:
            clauses.append(
                "EXISTS (SELECT 1 FROM task_tracks tt INNER JOIN sync_tasks st ON st.id = tt.task_id WHERE tt.netease_song_id = tm.netease_song_id)"
            )
        if status and status != "all":
            if status == "pending":
                clauses.append("tm.status IN ('review', 'unmatched')")
            else:
                clauses.append("tm.status = ?")
                params.append(status)
        if search.strip():
            like = f"%{search.strip()}%"
            clauses.append(
                "(tm.netease_title LIKE ? OR tm.netease_artist LIKE ? OR tm.apple_title LIKE ? OR tm.apple_artist LIKE ?)"
            )
            params.extend([like, like, like, like])
        params.extend([limit, offset])
        order_extra = "tt.position ASC, tm.updated_at DESC" if task_id is not None else "tm.updated_at DESC"
        sql = f"""
            SELECT tm.* FROM track_matches tm
            {joins}
            WHERE {' AND '.join(clauses)}
            ORDER BY
                CASE tm.status
                    WHEN 'review' THEN 0
                    WHEN 'unmatched' THEN 1
                    WHEN 'manual' THEN 2
                    WHEN 'matched' THEN 3
                    ELSE 4
                END,
                {order_extra}
            LIMIT ? OFFSET ?
        """
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_match(r) for r in rows]

    def count_track_matches(
        self,
        storefront: str,
        task_id: Optional[int] = None,
        active_tasks_only: bool = False,
    ) -> Dict[str, int]:
        with self._lock:
            if task_id is not None:
                rows = self._conn.execute(
                    """
                    SELECT tm.status, COUNT(*) AS cnt
                    FROM track_matches tm
                    INNER JOIN task_tracks tt ON tt.netease_song_id = tm.netease_song_id AND tt.task_id = ?
                    WHERE tm.storefront = ?
                    GROUP BY tm.status
                    """,
                    (int(task_id), storefront.lower()),
                ).fetchall()
            elif active_tasks_only:
                rows = self._conn.execute(
                    """
                    SELECT tm.status, COUNT(*) AS cnt
                    FROM track_matches tm
                    WHERE tm.storefront = ?
                      AND EXISTS (
                          SELECT 1 FROM task_tracks tt
                          INNER JOIN sync_tasks st ON st.id = tt.task_id
                          WHERE tt.netease_song_id = tm.netease_song_id
                      )
                    GROUP BY tm.status
                    """,
                    (storefront.lower(),),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT status, COUNT(*) AS cnt FROM track_matches WHERE storefront = ? GROUP BY status",
                    (storefront.lower(),),
                ).fetchall()
        counts = {"matched": 0, "manual": 0, "review": 0, "unmatched": 0, "ignored": 0}
        for r in rows:
            counts[r["status"]] = int(r["cnt"])
        counts["pending"] = counts["review"] + counts["unmatched"]
        counts["total"] = sum(counts[k] for k in ("matched", "manual", "review", "unmatched", "ignored"))
        return counts

    def delete_track_match(self, netease_song_id: str, storefront: str) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM track_matches WHERE netease_song_id = ? AND storefront = ?",
                (str(netease_song_id), storefront.lower()),
            )
            self._conn.commit()
            return cur.rowcount > 0

    # ---------- Sync Runs ----------

    @staticmethod
    def _row_to_run(row: sqlite3.Row) -> Dict[str, Any]:
        item = dict(row)
        try:
            item["details"] = json.loads(item.get("details_json") or "{}")
        except json.JSONDecodeError:
            item["details"] = {}
        item.pop("details_json", None)
        return item

    def create_sync_run(self, task_id: Optional[int], task_name: str, trigger_type: str) -> int:
        now = utc_now_iso()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO sync_runs (task_id, task_name, trigger_type, status, started_at)
                VALUES (?, ?, ?, 'running', ?)
                """,
                (task_id, task_name, trigger_type, now),
            )
            self._conn.commit()
            return int(cur.lastrowid)

    def finish_sync_run(self, run_id: int, data: Dict[str, Any]) -> Dict[str, Any]:
        now = utc_now_iso()
        details_json = json.dumps(data.get("details") or {}, ensure_ascii=False)
        with self._lock:
            self._conn.execute(
                """
                UPDATE sync_runs SET
                    status = ?,
                    total_tracks = ?,
                    matched_tracks = ?,
                    added_tracks = ?,
                    removed_tracks = ?,
                    review_tracks = ?,
                    unmatched_tracks = ?,
                    error_message = ?,
                    details_json = ?,
                    finished_at = ?
                WHERE id = ?
                """,
                (
                    data.get("status", "success"),
                    int(data.get("total_tracks", 0)),
                    int(data.get("matched_tracks", 0)),
                    int(data.get("added_tracks", 0)),
                    int(data.get("removed_tracks", 0)),
                    int(data.get("review_tracks", 0)),
                    int(data.get("unmatched_tracks", 0)),
                    data.get("error_message", "") or "",
                    details_json,
                    now,
                    run_id,
                ),
            )
            self._conn.commit()
            row = self._conn.execute("SELECT * FROM sync_runs WHERE id = ?", (run_id,)).fetchone()
        return self._row_to_run(row)

    def list_sync_runs(self, limit: int = 40, task_id: Optional[int] = None) -> List[Dict[str, Any]]:
        with self._lock:
            if task_id is not None:
                rows = self._conn.execute(
                    "SELECT * FROM sync_runs WHERE task_id = ? ORDER BY id DESC LIMIT ?",
                    (task_id, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM sync_runs ORDER BY id DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._row_to_run(r) for r in rows]

    def get_sync_run(self, run_id: int) -> Optional[Dict[str, Any]]:
        with self._lock:
            row = self._conn.execute("SELECT * FROM sync_runs WHERE id = ?", (run_id,)).fetchone()
        return self._row_to_run(row) if row else None

    def clear_sync_runs(self) -> int:
        """Delete finished/historical sync run logs (keeps any currently running row)."""
        with self._lock:
            cur = self._conn.execute("DELETE FROM sync_runs WHERE status != 'running'")
            self._conn.commit()
            return int(cur.rowcount)

    # ---------- Archive Playlists ----------

    def record_archive_playlist(
        self, task_id: int, apple_playlist_id: str, playlist_name: str, archive_date: str
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO archive_playlists (task_id, apple_playlist_id, playlist_name, archive_date, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (task_id, apple_playlist_id, playlist_name, archive_date, utc_now_iso()),
            )
            self._conn.commit()

    def list_archive_playlists(self, task_id: int) -> List[Dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM archive_playlists WHERE task_id = ? ORDER BY archive_date DESC",
                (task_id,),
            ).fetchall()
        return [dict(r) for r in rows]

    def delete_archive_playlist_record(self, record_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM archive_playlists WHERE id = ?", (record_id,))
            self._conn.commit()
