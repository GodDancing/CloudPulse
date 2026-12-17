from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    timezone: str
    data_dir: Path
    web_password: str
    netease_api_base_url: str
    default_sync_time: str
    log_level: str
    use_system_proxy: bool = False

    @property
    def db_path(self) -> Path:
        return self.data_dir / "sync.db"

    @property
    def key_path(self) -> Path:
        return self.data_dir / ".secret.key"


def load_settings() -> Settings:
    data_dir = Path(os.getenv("DATA_DIR", "./data")).expanduser().resolve()
    data_dir.mkdir(parents=True, exist_ok=True)
    return Settings(
        host=os.getenv("HOST", "0.0.0.0"),
        port=int(os.getenv("PORT", "8787")),
        timezone=os.getenv("TZ", "Asia/Shanghai"),
        data_dir=data_dir,
        web_password=os.getenv("WEB_PASSWORD", "").strip(),
        netease_api_base_url=os.getenv("NETEASE_API_BASE_URL", "").strip().rstrip("/"),
        default_sync_time=os.getenv("DEFAULT_SYNC_TIME", "07:00").strip(),
        log_level=os.getenv("LOG_LEVEL", "INFO").upper(),
        use_system_proxy=os.getenv("USE_SYSTEM_PROXY", "false").strip().lower() in ("1", "true", "yes"),
    )


settings = load_settings()
