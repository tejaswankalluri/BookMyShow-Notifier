"""Environment-only configuration (replaces env.js + Lambda env vars)."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    telegram_bot_token: str
    database_path: Path = Path("data/bookmyshow.db")

    # Password gate: when set, users must /unlock <password> before using the
    # bot. Users with existing enrollments are grandfathered in. Empty = open.
    bot_password: str = ""

    # BookMyShow v3 venue API (proven in the curl_cffi spike, /tmp/opencode).
    bms_region_code: str = "HYD"
    bms_region_slug: str = "hyderabad"
    bms_impersonate: str = "chrome"
    bms_impersonate_fallbacks: tuple[str, ...] = ("firefox", "safari")
    bms_challenge_cooldown_seconds: float = 300.0
    bms_timeout_seconds: float = 20.0

    # Liveness heartbeat for the Docker HEALTHCHECK (see healthcheck.py).
    heartbeat_path: Path = Path("/tmp/bookmyshow-bot-heartbeat")
    heartbeat_interval_seconds: int = 30
    heartbeat_max_age_seconds: float = 180.0

    # Scheduler (replaces EventBridge crons in serverless.yml).
    remainder_interval_seconds: int = 120
    remainder_concurrency: int = 5

    # Per-seat unblock watcher (watch:unblock enrollments).
    unblock_interval_seconds: int = 120
    unblock_alert_cooldown_seconds: int = 600

    log_level: str = "INFO"

    @classmethod
    def from_env(cls) -> Settings:
        token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            raise RuntimeError(
                "TELEGRAM_BOT_TOKEN is not set. Copy .env.example to .env and fill it in."
            )
        return cls(
            telegram_bot_token=token,
            database_path=Path(os.environ.get("DATABASE_PATH", "data/bookmyshow.db")),
            bot_password=os.environ.get("BOT_PASSWORD", "").strip(),
            bms_region_code=os.environ.get("BMS_REGION_CODE", "HYD"),
            bms_region_slug=os.environ.get("BMS_REGION_SLUG", "hyderabad"),
            bms_impersonate=os.environ.get("BMS_IMPERSONATE", "chrome"),
            bms_impersonate_fallbacks=tuple(
                p.strip()
                for p in os.environ.get("BMS_IMPERSONATE_FALLBACKS", "firefox,safari").split(",")
                if p.strip()
            ),
            bms_challenge_cooldown_seconds=float(
                os.environ.get("BMS_CHALLENGE_COOLDOWN_SECONDS", "300")
            ),
            bms_timeout_seconds=float(os.environ.get("BMS_TIMEOUT_SECONDS", "20")),
            heartbeat_path=Path(
                os.environ.get("HEARTBEAT_PATH", "/tmp/bookmyshow-bot-heartbeat")
            ),
            heartbeat_interval_seconds=int(os.environ.get("HEARTBEAT_INTERVAL_SECONDS", "30")),
            heartbeat_max_age_seconds=float(
                os.environ.get("HEARTBEAT_MAX_AGE_SECONDS", "180")
            ),
            remainder_interval_seconds=int(
                os.environ.get("REMAINDER_INTERVAL_SECONDS", "120")
            ),
            remainder_concurrency=int(os.environ.get("REMAINDER_CONCURRENCY", "5")),
            unblock_interval_seconds=int(os.environ.get("UNBLOCK_INTERVAL_SECONDS", "120")),
            unblock_alert_cooldown_seconds=int(
                os.environ.get("UNBLOCK_ALERT_COOLDOWN_SECONDS", "600")
            ),
            log_level=os.environ.get("LOG_LEVEL", "INFO"),
        )
