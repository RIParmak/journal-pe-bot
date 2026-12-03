"""Загрузка настроек из .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, time
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)).strip())
    except (TypeError, ValueError):
        return default


def _env_time(name: str, default: str) -> time:
    raw = os.getenv(name, default).strip()
    try:
        hours, minutes = raw.split(":", 1)
        return time(int(hours), int(minutes))
    except (TypeError, ValueError):
        return time(0, 0)


def _env_date(name: str, default: str = "") -> date | None:
    raw = os.getenv(name, default).strip()
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except ValueError:
        return None


def _env_path(name: str, default: str) -> Path:
    raw = Path(os.getenv(name, default).strip() or default)
    if not raw.is_absolute():
        raw = BASE_DIR / raw
    return raw


@dataclass(frozen=True)
class Config:
    bot_token: str
    db_path: Path
    secret_key_path: Path
    tz: str
    booking_lead_days: int
    booking_open_time: time
    poll_lead_seconds: int
    poll_timeout_minutes: int
    dry_run: bool
    request_timeout: int
    max_workers: int
    log_level: str
    base_url: str = "https://journal.unn.ru"
    semester_end: date | None = None
    plan_reminder_time: time = time(12, 0)
    daily_digest_time: time = time(20, 0)
    spot_retry_hours: int = 2
    credit_attended_threshold: int = 29

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.tz)


def load_config() -> Config:
    load_dotenv(BASE_DIR / ".env")
    return Config(
        bot_token=os.getenv("BOT_TOKEN", "").strip(),
        db_path=_env_path("DB_PATH", "data/bot.sqlite3"),
        secret_key_path=_env_path("SECRET_KEY_PATH", "data/secret.key"),
        tz=os.getenv("TZ", "Europe/Moscow").strip() or "Europe/Moscow",
        booking_lead_days=_env_int("BOOKING_LEAD_DAYS", 15),
        booking_open_time=_env_time("BOOKING_OPEN_TIME", "00:00"),
        poll_lead_seconds=_env_int("POLL_LEAD_SECONDS", 10),
        poll_timeout_minutes=_env_int("POLL_TIMEOUT_MINUTES", 20),
        dry_run=_env_bool("DRY_RUN", False),
        request_timeout=_env_int("REQUEST_TIMEOUT", 20),
        max_workers=max(1, _env_int("MAX_WORKERS", 4)),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
        base_url=(os.getenv("BASE_URL", "https://journal.unn.ru").strip() or "https://journal.unn.ru").rstrip("/"),
        semester_end=_env_date("SEMESTER_END", "2026-12-26"),
        plan_reminder_time=_env_time("PLAN_REMINDER_TIME", "12:00"),
        daily_digest_time=_env_time("DAILY_DIGEST_TIME", "20:00"),
        spot_retry_hours=max(0, _env_int("SPOT_RETRY_HOURS", 2)),
        credit_attended_threshold=max(
            0, _env_int("CREDIT_ATTENDED_THRESHOLD", 29)
        ),
    )
