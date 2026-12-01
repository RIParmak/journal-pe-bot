"""Точка входа Telegram-бота."""

from __future__ import annotations

import asyncio
import logging
import sys
from datetime import datetime
from logging.handlers import RotatingFileHandler

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.fsm.storage.memory import MemoryStorage
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from app.bot import BotApp
from app.config import BASE_DIR, Config, load_config
from app.crypto import SecretBox
from app.db import Database


def setup_logging(config: Config) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    try:
        data_dir = BASE_DIR / "data"
        data_dir.mkdir(parents=True, exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                data_dir / "bot.log",
                maxBytes=2_000_000,
                backupCount=3,
                encoding="utf-8",
            )
        )
    except OSError:
        pass
    formatter = logging.Formatter(
        "%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    formatter.converter = lambda timestamp: datetime.fromtimestamp(
        timestamp, config.tzinfo
    ).timetuple()
    for handler in handlers:
        handler.setFormatter(formatter)
    logging.basicConfig(
        level=getattr(logging, config.log_level, logging.INFO),
        handlers=handlers,
        force=True,
    )


async def main() -> int:
    config = load_config()
    if not config.bot_token:
        print(
            "BOT_TOKEN не задан.\n\n"
            "1. Создайте бота через @BotFather (/newbot).\n"
            "2. Откройте .env и впишите токен в строку BOT_TOKEN=...\n"
            "3. Запустите start_bot.bat или python run.py.",
            file=sys.stderr,
        )
        return 2

    setup_logging(config)
    logger = logging.getLogger("run")
    logger.info("Запуск бота, DRY_RUN=%s, TZ=%s", config.dry_run, config.tz)

    db = Database(config.db_path)
    db.init()
    box = SecretBox(config.secret_key_path)
    bot = Bot(
        config.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    scheduler = AsyncIOScheduler(timezone=config.tzinfo)
    app = BotApp(config, db, box, bot, scheduler)

    dispatcher = Dispatcher(storage=MemoryStorage())
    dispatcher.include_router(app.router)
    dispatcher.errors.register(app.on_error)
    dispatcher.startup.register(app.on_startup)
    dispatcher.shutdown.register(app.on_shutdown)

    try:
        await dispatcher.start_polling(
            bot,
            allowed_updates=dispatcher.resolve_used_update_types(),
        )
    finally:
        await bot.session.close()
        db.close()
        logger.info("Бот остановлен")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        pass
