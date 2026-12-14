"""APScheduler wiring — replaces the EventBridge crons in serverless.yml.

remainder: every `remainder_interval_seconds` (was cron(*/2 * * * ? *))
cleanup:   daily 00:00 UTC (was cron(0 0 * * ? *), EventBridge runs UTC)
"""
from __future__ import annotations

import logging

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from .config import Settings
from .db.repository import RequestRepository
from .services.bms_client import BmsClient
from .services.notify import SendMessage, daily_cleanup, remainder_job
from .services.unblock_watch import unblock_job

log = logging.getLogger(__name__)


def build_scheduler(
    settings: Settings,
    repo: RequestRepository,
    bms: BmsClient,
    send: SendMessage,
) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone="UTC")

    async def _remainder() -> None:
        try:
            await remainder_job(repo, bms, send, concurrency=settings.remainder_concurrency)
        except Exception:  # noqa: BLE001 - a failed tick must not kill the scheduler
            log.exception("remainder job failed")

    async def _cleanup() -> None:
        try:
            await daily_cleanup(repo)
        except Exception:  # noqa: BLE001
            log.exception("daily cleanup failed")

    async def _unblock() -> None:
        try:
            await unblock_job(
                repo,
                bms,
                send,
                concurrency=settings.remainder_concurrency,
                alert_cooldown_seconds=settings.unblock_alert_cooldown_seconds,
            )
        except Exception:  # noqa: BLE001 - a failed tick must not kill the scheduler
            log.exception("unblock job failed")

    async def _heartbeat() -> None:
        try:
            settings.heartbeat_path.parent.mkdir(parents=True, exist_ok=True)
            settings.heartbeat_path.touch()
        except Exception:  # noqa: BLE001
            log.exception("heartbeat touch failed")

    scheduler.add_job(
        _remainder,
        trigger=IntervalTrigger(seconds=settings.remainder_interval_seconds),
        id="remainder",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        _unblock,
        trigger=IntervalTrigger(seconds=settings.unblock_interval_seconds),
        id="unblock_watch",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        _cleanup,
        trigger=CronTrigger(hour=0, minute=0, timezone="UTC"),
        id="daily_cleanup",
        max_instances=1,
        coalesce=True,
    )
    scheduler.add_job(
        _heartbeat,
        trigger=IntervalTrigger(seconds=settings.heartbeat_interval_seconds),
        id="heartbeat",
        max_instances=1,
        coalesce=True,
    )
    return scheduler
