"""Entrypoint: Telegram long-polling + in-process scheduler in one process.

Replaces handler.js (webhook + 2 Lambda crons). No public HTTP endpoint is
exposed — the bot only makes outbound connections (Telegram API polling and
the BookMyShow API), so it runs happily behind NAT on a plain VM.
"""
from __future__ import annotations

import logging

from telegram.ext import Application, CallbackContext, CommandHandler

from .config import Settings
from .db.repository import RequestRepository
from .scheduler import build_scheduler
from .services.bms_client import BmsClient
from .telegram.handlers import (
    delete_enrollment,
    enroll,
    seats,
    start,
    track,
    unlock,
    venue_list,
    waiting_list,
)

log = logging.getLogger(__name__)


def build_application(settings: Settings) -> Application:
    repo = RequestRepository(settings.database_path)
    bms = BmsClient(settings)

    async def post_init(app: Application) -> None:
        await repo.init()
        app.bot_data["repo"] = repo
        app.bot_data["bms"] = bms
        app.bot_data["bot_password"] = settings.bot_password

        async def send(chat_id: int, text: str) -> None:
            await app.bot.send_message(chat_id=chat_id, text=text)

        scheduler = build_scheduler(settings, repo, bms, send)
        scheduler.start()
        app.bot_data["scheduler"] = scheduler
        log.info(
            "started db=%s impersonate=%s remainder_every=%ss",
            settings.database_path, settings.bms_impersonate,
            settings.remainder_interval_seconds,
        )

    async def post_stop(app: Application) -> None:
        scheduler = app.bot_data.get("scheduler")
        if scheduler is not None:
            scheduler.shutdown(wait=False)
        await bms.aclose()

    application = (
        Application.builder()
        .token(settings.telegram_bot_token)
        .post_init(post_init)
        .post_stop(post_stop)
        .build()
    )
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("unlock", unlock))
    application.add_handler(CommandHandler("enroll", enroll))
    application.add_handler(CommandHandler("wl", waiting_list))
    application.add_handler(CommandHandler("delete", delete_enrollment))
    application.add_handler(CommandHandler("cancel", delete_enrollment))
    application.add_handler(CommandHandler("seats", seats))
    application.add_handler(CommandHandler("track", track))
    application.add_handler(CommandHandler("search", track))
    application.add_handler(CommandHandler("venue", venue_list))
    application.add_error_handler(_on_error)
    return application


async def _on_error(update: object, context: CallbackContext) -> None:
    """Log handler errors without killing polling.

    `Forbidden: bot was blocked by the user` is expected for chats that
    blocked the bot (queued updates from before a token rotation); anything
    else gets a full traceback.
    """
    error = context.error
    if error is not None and "blocked by the user" in str(error):
        log.warning("send failed, user blocked the bot: %s", error)
        return
    log.exception("handler error", exc_info=error)


def main() -> None:
    settings = Settings.from_env()
    logging.basicConfig(
        level=getattr(logging, settings.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    application = build_application(settings)
    # drop_pending_updates=False (default): enrollments sent while the
    # container was restarting are delivered by Telegram on startup.
    application.run_polling()


if __name__ == "__main__":
    main()
