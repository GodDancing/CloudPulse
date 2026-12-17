from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.database import Database
from app.main import app


def test_database_encryption_and_match_cache(tmp_path: Path):
    cfg = Settings(
        host="127.0.0.1",
        port=8787,
        timezone="Asia/Shanghai",
        data_dir=tmp_path,
        web_password="",
        netease_api_base_url="",
        default_sync_time="07:00",
        log_level="INFO",
    )
    db = Database(cfg)
    try:
        db.set_setting("apple_media_user_token", "secret-mut-value", encrypted=True)
        assert db.get_setting("apple_media_user_token") == "secret-mut-value"

        # Ensure raw SQLite cell does not contain plaintext
        raw_row = db._conn.execute(
            "SELECT value FROM settings WHERE key = 'apple_media_user_token'"
        ).fetchone()
        assert raw_row["value"] != "secret-mut-value"

        task = db.create_task(
            {
                "name": "测试心动",
                "source_type": "heartbeat",
                "target_playlist_name": "测试目标",
                "update_mode": "replace",
            }
        )
        assert task["id"] > 0
        assert len(db.list_tasks()) == 1

        db.upsert_track_match(
            {
                "netease_song_id": "12345",
                "storefront": "cn",
                "netease_title": "晴天",
                "netease_artist": "周杰伦",
                "status": "review",
                "score": 76,
            }
        )
        counts = db.count_track_matches("cn")
        assert counts["review"] == 1
        assert counts["pending"] == 1

        # Verify task_tracks filtering
        db.upsert_track_match(
            {
                "netease_song_id": "99999",
                "storefront": "cn",
                "netease_title": "孤勇者",
                "netease_artist": "陈奕迅",
                "status": "unmatched",
                "score": 0,
            }
        )
        db.replace_task_tracks(task["id"], ["12345"])
        filtered = db.list_track_matches("cn", status="pending", task_id=task["id"])
        assert [x["netease_song_id"] for x in filtered] == ["12345"]
        t_counts = db.count_track_matches("cn", task_id=task["id"])
        assert t_counts["pending"] == 1 and t_counts["unmatched"] == 0
        # Active-tasks-only count excludes orphan track 99999 not in any current task
        active_counts = db.count_track_matches("cn", active_tasks_only=True)
        assert active_counts["pending"] == 1 and active_counts["unmatched"] == 0

        # Verify clear_sync_runs deletes finished logs without touching running logs or track_matches
        run1 = db.create_sync_run(task["id"], task["name"], "manual")
        db.finish_sync_run(run1, {"status": "success", "total_tracks": 1, "matched_tracks": 1})
        run_active = db.create_sync_run(task["id"], task["name"], "manual")
        deleted = db.clear_sync_runs()
        assert deleted == 1
        remaining_ids = [r["id"] for r in db.list_sync_runs()]
        assert remaining_ids == [run_active]
        assert db.get_track_match("12345", "cn") is not None
    finally:
        db.close()


def test_api_smoke_health_and_ui():
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        assert resp.json()["status"] == "ok"

        index = client.get("/")
        assert index.status_code == 200
        assert "CloudPulse" in index.text
        assert "仅匹配全部" in index.text
        assert "match-task-filter" in index.text

        prog = client.get("/api/progress")
        assert prog.status_code == 200
        assert "running" in prog.json() and "jobs" in prog.json()

        dash = client.get("/api/dashboard")
        assert dash.status_code == 200
        body = dash.json()
        assert "netease" in body and "apple" in body and "scheduler" in body


def test_netease_duplicate_set_cookie_extraction():
    import httpx
    from app.services.netease import extract_response_cookies

    resp = httpx.Response(
        200,
        headers=[
            ("set-cookie", "MUSIC_A_T=token_one; Path=/; Domain=.music.163.com"),
            ("set-cookie", "MUSIC_A_T=token_two; Path=/weapi; Domain=music.163.com"),
            ("set-cookie", "MUSIC_U=real_user_cookie; Path=/; HttpOnly"),
            ("set-cookie", "__csrf=abc123; Path=/"),
        ],
        request=httpx.Request("POST", "https://music.163.com/weapi/login/qrcode/client/login"),
    )
    cookies = extract_response_cookies(resp)
    assert cookies["MUSIC_U"] == "real_user_cookie"
    assert cookies["__csrf"] == "abc123"
    assert cookies["MUSIC_A_T"] in ("token_one", "token_two")


def test_notifier_channels_and_order(tmp_path: Path):
    from app.services.notifier import Notifier, _render_template
    from app.services.sync_engine import format_batch_notification_body, format_run_notification_body

    cfg = Settings(
        host="127.0.0.1",
        port=8787,
        timezone="Asia/Shanghai",
        data_dir=tmp_path,
        web_password="",
        netease_api_base_url="",
        default_sync_time="07:00",
        log_level="INFO",
    )
    db = Database(cfg)
    try:
        notifier = Notifier(db)
        # Legacy Bark auto-migration
        db.set_setting("notify_bark_url", "https://api.day.app/mykey123", encrypted=True)
        migrated = notifier.get_channels()
        assert len(migrated) == 1
        assert migrated[0]["type"] == "bark"
        assert migrated[0]["config"]["device_key"] == "mykey123"

        # Save multi-channel encrypted list
        saved = notifier.save_channels(
            [
                {"type": "serverchan", "config": {"send_key": "SCT123"}},
                {"type": "telegram", "config": {"bot_token": "123:abc", "chat_id": "999", "topic_id": "5"}},
                {"type": "smtp", "config": {"use_ssl": True, "need_login": True, "host": "smtp.qq.com", "port": "465", "sender": "a@b.com", "recipient": "c@d.com"}},
                {"type": "webhook", "config": {"preset": "custom", "url": "https://example.com/hook", "headers": "X-Test: 1", "body_template": '{"t":"{title}","c":"{content}"}'}},
            ]
        )
        assert len(saved) == 4
        loaded = notifier.get_channels()
        assert [c["type"] for c in loaded] == ["serverchan", "telegram", "smtp", "webhook"]
        # Raw DB row must be encrypted
        raw = db._conn.execute("SELECT value FROM settings WHERE key = 'notify_channels'").fetchone()["value"]
        assert "SCT123" not in raw

        # JSON template escaping handles quotes & newlines cleanly
        rendered = _render_template('{"t":"{title}","c":"{content}"}', 'A "B"', "line1\nline2", "2026-12-17", json_mode=True)
        import json as _json
        parsed = _json.loads(rendered)
        assert parsed["t"] == 'A "B"'
        assert parsed["c"] == "line1\nline2"
    finally:
        db.close()

    # Verify strict notification order: top counts -> Review -> Unmatched -> Matched
    body = format_run_notification_body(
        total_tracks=4,
        review_items=[{"netease_title": "RevSong", "netease_artist": "ArtR", "reason": "中等置信度"}],
        unmatched_items=[{"netease_title": "FailSong", "netease_artist": "ArtF"}],
        matched_items=[
            {"netease_title": "OkSong1", "netease_artist": "ArtM", "apple_title": "OkSong1", "score": 95},
            {"netease_title": "OkSong2", "netease_artist": "ArtM", "apple_title": "OkSong2", "score": 90},
        ],
        added_count=2,
        removed_count=0,
    )
    first_line = body.splitlines()[0]
    assert "待审核 1" in first_line and "失败 1" in first_line and "成功 2" in first_line
    idx_rev = body.index("🟡 待审核（1）")
    idx_fail = body.index("🔴 匹配失败（1）")
    idx_ok = body.index("🟢 匹配成功（2）")
    assert idx_rev < idx_fail < idx_ok

    batch_body = format_batch_notification_body(
        [
            {
                "task_name": "心动模式",
                "status": "partial",
                "total_tracks": 3,
                "review_tracks": 1,
                "unmatched_tracks": 1,
                "matched_tracks": 1,
                "added_tracks": 1,
                "removed_tracks": 0,
                "details": {
                    "review": [{"netease_title": "R1", "netease_artist": "A1"}],
                    "unmatched": [{"netease_title": "U1", "netease_artist": "A2"}],
                    "matched": [{"netease_title": "M1", "netease_artist": "A3", "apple_title": "AM1"}],
                },
            }
        ]
    )
    assert "待审核 1" in batch_body.splitlines()[0] and "失败 1" in batch_body.splitlines()[0] and "成功 1" in batch_body.splitlines()[0]
    assert batch_body.index("🟡 待审核（1）") < batch_body.index("🔴 匹配失败（1）") < batch_body.index("🟢 匹配成功（1）")


def test_full_config_export_and_import_roundtrip(tmp_path: Path, monkeypatch):
    import asyncio
    import app.main as main_mod
    from app.services.notifier import Notifier
    from app.services.scheduler import SyncScheduler
    from app.services.sync_engine import SyncEngine

    async def _run() -> None:
        cfg_a = Settings(
            host="127.0.0.1",
            port=8787,
            timezone="Asia/Shanghai",
            data_dir=tmp_path / "inst_a",
            web_password="",
            netease_api_base_url="",
            default_sync_time="07:00",
            log_level="INFO",
        )
        cfg_b = Settings(
            host="127.0.0.1",
            port=8787,
            timezone="Asia/Shanghai",
            data_dir=tmp_path / "inst_b",
            web_password="",
            netease_api_base_url="",
            default_sync_time="07:00",
            log_level="INFO",
        )
        db_a = Database(cfg_a)
        db_b = Database(cfg_b)
        try:
            # Populate Instance A
            notifier_a = Notifier(db_a)
            engine_a = SyncEngine(db_a, notifier_a)
            sched_a = SyncScheduler(db_a, engine_a)
            db_a.set_setting("ui_theme", "apple-music")
            db_a.set_setting("ui_color_mode", "dark")
            db_a.set_setting("schedule_time", "08:30")
            db_a.set_setting("netease_cookie", "MUSIC_U=secret_ne_cookie", encrypted=True)
            db_a.set_setting("apple_media_user_token", "secret_am_mut", encrypted=True)
            notifier_a.save_channels([{"type": "bark", "config": {"server": "https://api.day.app", "device_key": "bark_secret_1"}}])
            t = db_a.create_task(
                {
                    "name": "测试日推",
                    "source_type": "daily_recommend",
                    "target_playlist_name": "AM 日推",
                    "update_mode": "replace",
                }
            )
            db_a.replace_task_tracks(t["id"], ["1001"])
            db_a.upsert_track_match(
                {
                    "netease_song_id": "1001",
                    "storefront": "cn",
                    "netease_title": "晴天",
                    "netease_artist": "周杰伦",
                    "apple_song_id": "am-1001",
                    "apple_title": "晴天",
                    "apple_artist": "周杰伦",
                    "score": 100,
                    "status": "manual",
                    "manual_override": True,
                }
            )

            # Export from Instance A (both sanitized and full)
            monkeypatch.setattr(main_mod, "db", db_a)
            monkeypatch.setattr(main_mod, "notifier", notifier_a)
            monkeypatch.setattr(main_mod, "sync_engine", engine_a)
            monkeypatch.setattr(main_mod, "sync_scheduler", sched_a)

            sanitized = await main_mod.export_full_config(include_tasks_and_matches=True, include_secrets=False)
            assert "credentials" not in sanitized
            assert sanitized["settings"]["notify_channels"][0]["config"]["device_key"] == ""

            full_backup = await main_mod.export_full_config(include_tasks_and_matches=True, include_secrets=True)
            assert full_backup["schema"] == "cloudpulse_backup"
            assert full_backup["credentials"]["netease_cookie"] == "MUSIC_U=secret_ne_cookie"
            assert full_backup["settings"]["notify_channels"][0]["config"]["device_key"] == "bark_secret_1"

            # Import into brand-new Instance B (separate Fernet secret key!)
            notifier_b = Notifier(db_b)
            engine_b = SyncEngine(db_b, notifier_b)
            sched_b = SyncScheduler(db_b, engine_b)
            monkeypatch.setattr(main_mod, "db", db_b)
            monkeypatch.setattr(main_mod, "notifier", notifier_b)
            monkeypatch.setattr(main_mod, "sync_engine", engine_b)
            monkeypatch.setattr(main_mod, "sync_scheduler", sched_b)

            imp_res = await main_mod.import_full_config(
                main_mod.ConfigImportRequest(backup=full_backup, replace_tasks=True)
            )
            sm = imp_res["summary"]
            assert sm["settings_restored"] is True
            assert sm["credentials_restored"] is True
            assert sm["tasks_imported"] == 1
            assert sm["matches_imported"] == 1

            assert db_b.get_setting("ui_theme") == "apple-music"
            assert db_b.get_setting("schedule_time") == "08:30"
            assert db_b.get_setting("netease_cookie") == "MUSIC_U=secret_ne_cookie"
            assert db_b.get_setting("apple_media_user_token") == "secret_am_mut"
            assert notifier_b.get_channels()[0]["config"]["device_key"] == "bark_secret_1"
            assert len(db_b.list_tasks()) == 1
            restored_match = db_b.get_track_match("1001", "cn")
            assert restored_match is not None and restored_match["manual_override"] is True
        finally:
            db_a.close()
            db_b.close()

    asyncio.run(_run())


def test_playlist_description_template_rendering_and_storage(tmp_path: Path):
    from app.services.sync_engine import _build_playlist_description

    cfg = Settings(
        host="127.0.0.1",
        port=8787,
        timezone="Asia/Shanghai",
        data_dir=tmp_path,
        web_password="",
        netease_api_base_url="",
        default_sync_time="07:00",
        log_level="INFO",
    )
    db = Database(cfg)
    try:
        custom_tpl = "CloudPulse · {task_name} · {matched}/{total} · {unknown_var}"
        t = db.create_task(
            {
                "name": "网易云 · 心动模式",
                "source_type": "heartbeat",
                "target_playlist_name": "网易云 · 心动模式",
                "playlist_description_template": custom_tpl,
            }
        )
        assert t["playlist_description_template"] == custom_tpl

        default_rendered = _build_playlist_description(
            task_name="网易云 · 心动模式",
            tz_name="Asia/Shanghai",
            stats={"matched": 62, "review": 2, "unmatched": 16, "total": 80, "ignored": 0},
        )
        assert default_rendered.startswith("CloudPulse · 同步自「网易云 · 心动模式」\n")
        assert default_rendered.endswith(" · 62成功 2待核验 16失败")

        custom_rendered = _build_playlist_description(
            task_name="网易云 · 心动模式",
            tz_name="Asia/Shanghai",
            template=custom_tpl,
            stats={"matched": 62, "review": 2, "unmatched": 16, "total": 80, "ignored": 0},
        )
        assert custom_rendered == "CloudPulse · 网易云 · 心动模式 · 62/80 · {unknown_var}"
    finally:
        db.close()
