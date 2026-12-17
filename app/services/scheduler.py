from __future__ import annotations

import logging
from typing import Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from app.config import settings as default_settings
from app.database import Database
from app.services.sync_engine import SyncEngine

logger = logging.getLogger(__name__)

DAILY_JOB_ID = "cloudpulse_daily_sync"


class SyncScheduler:
    """Manages the daily scheduled sync job with live DB-driven reconfiguration."""

    def __init__(self, db: Database, engine: SyncEngine):
        self.db = db
        self.engine = engine
        self.scheduler = AsyncIOScheduler()
        self._started = False

    def start(self) -> None:
        if not self._started:
            self.scheduler.start()
            self._started = True
        self.reload()

    def shutdown(self) -> None:
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False

    def reload(self) -> None:
        if not self._started:
            return
        if self.scheduler.get_job(DAILY_JOB_ID):
            self.scheduler.remove_job(DAILY_JOB_ID)

        enabled = self.db.get_setting_bool("schedule_enabled", True)
        if not enabled:
            logger.info("Daily sync scheduler disabled by user settings")
            return

        time_str = (self.db.get_setting("schedule_time", default_settings.default_sync_time) or "07:00").strip()
        tz_name = (self.db.get_setting("schedule_timezone", default_settings.timezone) or "Asia/Shanghai").strip()

        hour, minute = 7, 0
        try:
            parts = time_str.split(":")
            hour = max(0, min(23, int(parts[0])))
            minute = max(0, min(59, int(parts[1])))
        except Exception:
            logger.warning("Invalid schedule_time %r, falling back to 07:00", time_str)

        try:
            trigger = CronTrigger(hour=hour, minute=minute, timezone=tz_name)
        except Exception:
            logger.warning("Invalid timezone %r, falling back to UTC", tz_name)
            trigger = CronTrigger(hour=hour, minute=minute, timezone="UTC")

        self.scheduler.add_job(
            self._run_daily_job,
            trigger=trigger,
            id=DAILY_JOB_ID,
            replace_existing=True,
            coalesce=True,
            max_instances=1,
        )
        logger.info("Scheduled daily sync at %02d:%02d (%s)", hour, minute, tz_name)

    async def _run_daily_job(self) -> None:
        logger.info("Starting scheduled daily sync run")
        await self.engine.run_all_enabled(trigger_type="scheduled", dry_run=False)

    def next_run_iso(self) -> Optional[str]:
        if not self._started:
            return None
        job = self.scheduler.get_job(DAILY_JOB_ID)
        if not job or not job.next_run_time:
            return None
        return job.next_run_time.isoformat()
