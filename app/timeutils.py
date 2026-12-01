"""Работа с датами и часовым поясом."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

DEFAULT_TZ = "Europe/Moscow"


def now_msk(tz: ZoneInfo | None = None) -> datetime:
    return datetime.now(tz or ZoneInfo(DEFAULT_TZ))


def week_start(value: date) -> date:
    return value - timedelta(days=value.weekday())


def lesson_open_datetime(
    lesson_date: date,
    lead_days: int,
    open_time: time,
    tz: ZoneInfo,
) -> datetime:
    """Момент открытия записи: за lead_days дней до занятия в open_time."""
    return datetime.combine(lesson_date - timedelta(days=lead_days), open_time, tzinfo=tz)


def lesson_start_datetime(lesson_date: date, start_time: str, tz: ZoneInfo) -> datetime:
    hours, minutes = map(int, start_time.split(":"))
    return datetime.combine(lesson_date, time(hours, minutes), tzinfo=tz)


def format_date(value: date) -> str:
    return value.strftime("%d.%m.%Y")
