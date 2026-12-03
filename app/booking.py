"""Планировщик автозаписи на секции."""

from __future__ import annotations

import asyncio
import logging
from datetime import date, datetime, timedelta, timezone
from typing import Callable

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

from . import ui
from .config import Config
from .db import Database, PlanEntry, SpotRetry, Watch
from .journal import (
    PAIR_TIMES,
    STATUS_AVAILABLE,
    STATUS_BOOKED,
    STATUS_UNKNOWN,
    AuthError,
    JournalClient,
    JournalError,
    Lesson,
    LessonInfo,
)
from .timeutils import lesson_open_datetime, lesson_start_datetime, now_msk, week_start

logger = logging.getLogger(__name__)

POLL_INTERVAL_SECONDS = 3
RETRY_INTERVAL_SECONDS = 5
PLAN_DEBOUNCE_SECONDS = 10


def _norm(value: str | None) -> str:
    return " ".join((value or "").split()).casefold()


def _section_matches(entry: PlanEntry, info: LessonInfo) -> bool:
    if not entry.title:
        return True
    return (
        _norm(entry.title) == _norm(info.title)
        and (not entry.teacher or _norm(entry.teacher) == _norm(info.teacher))
        and (not entry.place or _norm(entry.place) == _norm(info.place))
    )


class BookingManager:
    def __init__(
        self,
        bot: Bot,
        db: Database,
        config: Config,
        scheduler: AsyncIOScheduler,
        client_factory: Callable[[int], JournalClient],
    ) -> None:
        self.bot = bot
        self.db = db
        self.config = config
        self.scheduler = scheduler
        self.client_factory = client_factory
        self._locks: dict[int, asyncio.Lock] = {}
        self._plan_active: set[tuple[int, date]] = set()
        self._plan_workers: dict[tuple[int, date], asyncio.Task[None]] = {}
        self._plan_generation: dict[tuple[int, date], int] = {}

    # --- публичное API -------------------------------------------------

    def load_pending(self) -> None:
        for watch in self.db.list_pending_watches():
            self.schedule_watch(watch)

    def schedule_watch(self, watch: Watch) -> None:
        tz = self.config.tzinfo
        lesson_date = date.fromisoformat(watch.lesson_date)
        open_dt = lesson_open_datetime(
            lesson_date, self.config.booking_lead_days, self.config.booking_open_time, tz
        )
        start_dt = lesson_start_datetime(lesson_date, watch.start_time, tz)
        now = now_msk(tz)

        if start_dt <= now:
            self.db.update_watch_status(watch.id, "expired")
            return

        run_at = open_dt - timedelta(seconds=self.config.poll_lead_seconds)
        if run_at <= now:
            run_at = now + timedelta(seconds=2)

        job_id = f"watch:{watch.id}"
        try:
            self.scheduler.remove_job(job_id)
        except Exception:
            pass
        self.scheduler.add_job(
            self._job,
            "date",
            run_date=run_at,
            args=[watch.id],
            id=job_id,
            replace_existing=True,
            misfire_grace_time=3600,
            coalesce=True,
        )
        logger.info(
            "Автозапись %s (%s %s) запланирована на %s",
            watch.id, watch.lesson_date, watch.start_time, run_at.isoformat(),
        )

    def cancel_watch(self, watch: Watch) -> None:
        try:
            self.scheduler.remove_job(f"watch:{watch.id}")
        except Exception:
            pass

    def _still_active(self, watch: Watch) -> bool:
        current = self.db.get_watch(watch.id)
        if current is None or current.status != "pending":
            return False
        return self.db.get_user(watch.tg_id) is not None

    # --- план записи ----------------------------------------------------

    def load_plans(self) -> None:
        tz = self.config.tzinfo
        self.scheduler.add_job(
            self._plan_daily,
            CronTrigger(hour=0, minute=0, second=5, timezone=tz),
            id="plan:daily",
            replace_existing=True,
            coalesce=True,
            misfire_grace_time=3600,
        )
        self.scheduler.add_job(
            self._plan_reminder,
            CronTrigger(
                hour=self.config.plan_reminder_time.hour,
                minute=self.config.plan_reminder_time.minute,
                second=5,
                timezone=tz,
            ),
            id="plan:reminder",
            replace_existing=True,
            coalesce=True,
            misfire_grace_time=3600,
        )
        self.scheduler.add_job(
            self._daily_digest,
            CronTrigger(
                hour=self.config.daily_digest_time.hour,
                minute=self.config.daily_digest_time.minute,
                second=5,
                timezone=tz,
            ),
            id="daily:digest",
            replace_existing=True,
            coalesce=True,
            misfire_grace_time=3600,
        )

        retry_hours = self.config.spot_retry_hours
        if retry_hours > 0:
            self.scheduler.add_job(
                self._spot_retry_job,
                IntervalTrigger(hours=retry_hours),
                id="spot:retry",
                replace_existing=True,
                coalesce=True,
                misfire_grace_time=3600,
                next_run_time=now_msk(tz) + timedelta(seconds=10),
            )

        now = now_msk(tz)
        opening = datetime.combine(
            now.date(), self.config.booking_open_time, tzinfo=tz
        )
        if now >= opening + timedelta(seconds=2):
            self.scheduler.add_job(
                self._plan_catch_up,
                "date",
                run_date=now + timedelta(seconds=5),
                id="plan:catchup",
                replace_existing=True,
                misfire_grace_time=600,
            )
        reminder_at = datetime.combine(
            now.date(), self.config.plan_reminder_time, tzinfo=tz
        )
        if now >= reminder_at:
            self.scheduler.add_job(
                self._plan_reminder,
                "date",
                run_date=now + timedelta(seconds=10),
                id="plan:reminder:catchup",
                replace_existing=True,
                misfire_grace_time=600,
            )
        digest_at = datetime.combine(
            now.date(), self.config.daily_digest_time, tzinfo=tz
        )
        if now >= digest_at:
            self.scheduler.add_job(
                self._daily_digest,
                "date",
                run_date=now + timedelta(seconds=15),
                id="daily:digest:catchup",
                replace_existing=True,
                misfire_grace_time=600,
            )

    def _semester_allows(self, target: date) -> bool:
        end = self.config.semester_end
        return end is None or target <= end

    def schedule_plan_catch_up(self, tg_id: int) -> None:
        """Запустить план для сегодняшней цели после изменения слотов."""
        tz = self.config.tzinfo
        now = now_msk(tz)
        target = now.date() + timedelta(days=self.config.booking_lead_days)
        if not self._semester_allows(target):
            return
        if not self.db.get_plan_enabled(tg_id):
            return
        if not self.db.plan_entries_for_weekday(tg_id, target.weekday()):
            return
        opening = lesson_open_datetime(
            target,
            self.config.booking_lead_days,
            self.config.booking_open_time,
            tz,
        )
        if now < opening:
            return

        key = (tg_id, target)
        self._plan_generation[key] = self._plan_generation.get(key, 0) + 1
        worker = self._plan_workers.get(key)
        if worker is None or worker.done():
            self._plan_workers[key] = asyncio.create_task(
                self._plan_worker(tg_id, target)
            )

    async def _plan_worker(self, tg_id: int, target: date) -> None:
        key = (tg_id, target)
        try:
            while True:
                generation = self._plan_generation.get(key, 0)
                await asyncio.sleep(PLAN_DEBOUNCE_SECONDS)
                if self._plan_generation.get(key, 0) != generation:
                    continue

                if self.db.get_user(tg_id) is None:
                    return
                if not self.db.get_plan_enabled(tg_id):
                    return
                if not self.db.plan_entries_for_weekday(tg_id, target.weekday()):
                    return

                while key in self._plan_active:
                    await asyncio.sleep(3)
                ran = await self._process_plan_for_user(
                    tg_id, target, single_attempt=True
                )
                if not ran:
                    continue

                if self._plan_generation.get(key, 0) == generation:
                    return
        finally:
            if self._plan_workers.get(key) is asyncio.current_task():
                self._plan_workers.pop(key, None)

    async def _plan_daily(self) -> None:
        tz = self.config.tzinfo
        target = now_msk(tz).date() + timedelta(days=self.config.booking_lead_days)
        await self._run_plans_for_date(target)

    async def _plan_catch_up(self) -> None:
        tz = self.config.tzinfo
        target = now_msk(tz).date() + timedelta(days=self.config.booking_lead_days)
        await self._run_plans_for_date(target)

    async def _run_plans_for_date(self, target: date, force: bool = False) -> None:
        tg_ids = self.db.list_plan_tg_ids()
        if not tg_ids:
            return
        if not self._semester_allows(target):
            logger.info("План записи на %s: семестр завершён", target)
            await self._notify_semester_end(tg_ids)
            return
        if not force:
            tg_ids = [
                tg_id
                for tg_id in tg_ids
                if not self.db.notice_sent(
                    tg_id, target.isoformat(), "plan_daily"
                )
            ]
        if not tg_ids:
            logger.info("План записи на %s: уже обработан", target)
            return
        logger.info("План записи на %s: пользователей %s", target, len(tg_ids))
        tasks = [self._process_plan_for_user(tg_id, target) for tg_id in tg_ids]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        for tg_id, result in zip(tg_ids, results):
            if isinstance(result, Exception):
                logger.error("Ошибка плана %s: %s", tg_id, result)
            else:
                self.db.mark_notice(
                    tg_id, target.isoformat(), "plan_daily"
                )

    async def _notify_semester_end(self, tg_ids: list[int]) -> None:
        end = self.config.semester_end
        if end is None or now_msk(self.config.tzinfo).date() <= end:
            return
        for tg_id in tg_ids:
            if not self.db.get_plan_enabled(tg_id):
                continue
            if self.db.notice_sent(tg_id, "semester_end", "plan"):
                continue
            await self._notify(tg_id, ui.semester_end_text(end), ui.simple_back_kb())
            self.db.mark_notice(tg_id, "semester_end", "plan")

    # --- выполнение ----------------------------------------------------

    async def _job(self, watch_id: int) -> None:
        watch = self.db.get_watch(watch_id)
        if watch is None or watch.status != "pending":
            return
        if self.db.get_user(watch.tg_id) is None:
            self.db.update_watch_status(watch_id, "failed")
            return

        lock = self._locks.get(watch.tg_id)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[watch.tg_id] = lock

        async with lock:
            watch = self.db.get_watch(watch_id)
            if watch is None or watch.status != "pending":
                return
            try:
                await self._process(watch)
            except AuthError:
                self.db.update_watch_status(watch_id, "failed")
                await self._notify(
                    watch.tg_id,
                    "🔐 <b>Не удалось войти в журнал</b>\n\n"
                    "Пароль изменился или сессия не создаётся. "
                    "Отправьте /logout и войдите заново.",
                    ui.simple_back_kb(),
                )
            except Exception:
                logger.exception("Ошибка автозаписи %s", watch_id)
                self.db.update_watch_status(watch_id, "failed")
                created = self._add_watch_retry(watch, "внутренняя ошибка")
                await self._notify(
                    watch.tg_id,
                    "⚠️ <b>Автозапись не удалась</b>\n\n"
                    + self._lesson_header(watch)
                    + "\n\nВнутренняя ошибка бота. Проверьте расписание вручную."
                    + self._retry_note(created),
                    ui.after_booking_kb(week_start(date.fromisoformat(watch.lesson_date))),
                )

    async def _process(self, watch: Watch) -> None:
        tz = self.config.tzinfo
        client = self.client_factory(watch.tg_id)
        lesson_date = date.fromisoformat(watch.lesson_date)
        open_dt = lesson_open_datetime(
            lesson_date, self.config.booking_lead_days, self.config.booking_open_time, tz
        )
        start_dt = lesson_start_datetime(lesson_date, watch.start_time, tz)
        now = now_msk(tz)

        if start_dt <= now:
            self.db.update_watch_status(watch.id, "expired")
            await self._notify(
                watch.tg_id,
                "⌛ <b>Автозапись отменена</b>\n\n"
                + self._lesson_header(watch)
                + "\n\nЗанятие уже началось.",
                ui.after_booking_kb(week_start(lesson_date)),
            )
            return

        deadline = open_dt + timedelta(minutes=self.config.poll_timeout_minutes)
        if now > deadline:
            # Бот был выключен в момент открытия: одна быстрая попытка сейчас.
            deadline = now

        while True:
            if not self._still_active(watch):
                logger.info("Автозапись %s отменена пользователем", watch.id)
                return
            try:
                info = await asyncio.to_thread(client.eventinfo, watch.oid)
            except AuthError:
                raise
            except JournalError as exc:
                logger.warning("eventinfo %s: %s", watch.oid, exc)
                if now_msk(tz) >= deadline:
                    self.db.update_watch_status(watch.id, "failed")
                    created = self._add_watch_retry(watch, "ошибка связи с сайтом")
                    await self._notify(
                        watch.tg_id,
                        "⚠️ <b>Не удалось автозаписать</b>\n\n"
                        + self._lesson_header(watch)
                        + "\n\nОшибка связи с сайтом. Попробуйте записаться вручную."
                        + self._retry_note(created),
                        ui.after_booking_kb(week_start(lesson_date)),
                    )
                    return
                await asyncio.sleep(RETRY_INTERVAL_SECONDS)
                continue

            if info.can_cancel:
                self.db.update_watch_status(watch.id, "booked")
                await self._notify(
                    watch.tg_id,
                    "ℹ️ <b>Вы уже записаны</b>\n\n" + self._lesson_header(watch),
                    ui.after_booking_kb(week_start(lesson_date)),
                )
                return

            if info.can_book:
                if not self._still_active(watch):
                    logger.info("Автозапись %s отменена перед записью", watch.id)
                    return
                try:
                    booked_today = await asyncio.to_thread(
                        client.count_booked_on_date, lesson_date
                    )
                except AuthError:
                    raise
                except JournalError:
                    booked_today = 0
                if booked_today >= 2:
                    self.db.update_watch_status(watch.id, "limit")
                    await self._limit_notification(watch)
                    return
                if self.config.dry_run:
                    self.db.update_watch_status(watch.id, "dry_run")
                    await self._notify(
                        watch.tg_id,
                        "🧪 <b>Тестовый режим (DRY_RUN=1)</b>\n\n"
                        + self._lesson_header(watch)
                        + "\n\nАвтозапись сработала бы, но реальная запись не отправлена.",
                        ui.after_booking_kb(week_start(lesson_date)),
                    )
                    return

                result = None
                try:
                    result = await asyncio.to_thread(client.setsection, watch.oid, 0)
                except JournalError as exc:
                    logger.warning("setsection %s: %s", watch.oid, exc)

                if result is not None and result.ok:
                    confirmed = False
                    try:
                        info2 = await asyncio.to_thread(client.eventinfo, watch.oid)
                        confirmed = info2.can_cancel
                    except JournalError:
                        pass
                    if confirmed:
                        self.db.update_watch_status(watch.id, "booked")
                        await self._notify(
                            watch.tg_id,
                            "✅ <b>Автозапись выполнена!</b>\n\n"
                            + self._lesson_header(watch)
                            + "\n\nЗапись подтверждена на сайте.",
                            ui.after_booking_kb(week_start(lesson_date)),
                        )
                    else:
                        self.db.update_watch_status(watch.id, "unknown")
                        await self._notify(
                            watch.tg_id,
                            "⚠️ <b>Запись отправлена, но не подтверждена</b>\n\n"
                            + self._lesson_header(watch)
                            + "\n\nСайт ответил «Успешно добавлено», но проверка не "
                            "показала запись. Откройте «Мои записи» и проверьте вручную.",
                            ui.after_booking_kb(week_start(lesson_date)),
                        )
                    return

                if result is not None and "две секции" in result.message.lower():
                    self.db.update_watch_status(watch.id, "limit")
                    await self._limit_notification(watch)
                    return

                # Ответ мог потеряться, а запись — создаться. Проверяем перед повтором.
                try:
                    check = await asyncio.to_thread(client.eventinfo, watch.oid)
                    if check.can_cancel:
                        self.db.update_watch_status(watch.id, "booked")
                        await self._notify(
                            watch.tg_id,
                            "✅ <b>Автозапись выполнена!</b>\n\n"
                            + self._lesson_header(watch)
                            + "\n\nЗапись подтверждена на сайте.",
                            ui.after_booking_kb(week_start(lesson_date)),
                        )
                        return
                except JournalError:
                    pass

                if now_msk(tz) >= deadline:
                    self.db.update_watch_status(watch.id, "failed")
                    reason = result.message if result is not None else "нет ответа сайта"
                    created = self._add_watch_retry(watch, reason)
                    await self._notify(
                        watch.tg_id,
                        "⚠️ <b>Не удалось автозаписать</b>\n\n"
                        + self._lesson_header(watch)
                        + f"\n\nОтвет сайта: {ui.esc(reason)}"
                        + self._retry_note(created),
                        ui.after_booking_kb(week_start(lesson_date)),
                    )
                    return
                await asyncio.sleep(RETRY_INTERVAL_SECONDS)
                continue

            if info.message:
                low = info.message.lower()
                if "две секции" in low:
                    self.db.update_watch_status(watch.id, "limit")
                    await self._limit_notification(watch)
                    return
                if "нет мест" in low:
                    self.db.update_watch_status(watch.id, "full")
                    created = self._add_watch_retry(watch, "нет мест")
                    await self._notify(
                        watch.tg_id,
                        "⛔ <b>Нет мест</b>\n\n"
                        + self._lesson_header(watch)
                        + "\n\nНа эту секцию не осталось мест."
                        + self._retry_note(created),
                        ui.after_booking_kb(week_start(lesson_date)),
                    )
                    return
                self.db.update_watch_status(watch.id, "failed")
                created = self._add_watch_retry(watch, info.message)
                await self._notify(
                    watch.tg_id,
                    "⚠️ <b>Автозапись невозможна</b>\n\n"
                    + self._lesson_header(watch)
                    + f"\n\nСайт сообщает: {ui.esc(info.message)}"
                    + self._retry_note(created),
                    ui.after_booking_kb(week_start(lesson_date)),
                )
                return

            if now_msk(tz) >= deadline:
                self.db.update_watch_status(watch.id, "timeout")
                created = self._add_watch_retry(
                    watch, "кнопка записи не появилась"
                )
                await self._notify(
                    watch.tg_id,
                    "⌛ <b>Не удалось записаться автоматически</b>\n\n"
                    + self._lesson_header(watch)
                    + "\n\nКнопка записи не появилась за отведённое время. "
                    "Проверьте расписание вручную."
                    + self._retry_note(created),
                    ui.after_booking_kb(week_start(lesson_date)),
                )
                return

            await asyncio.sleep(POLL_INTERVAL_SECONDS)

    # --- проверка освободившихся мест ---------------------------------

    def _retry_lesson(self, retry: SpotRetry) -> Lesson:
        return Lesson(
            oid=retry.oid,
            date=date.fromisoformat(retry.lesson_date),
            pair=retry.pair,
            start=retry.start_time,
            end=retry.end_time,
            title=retry.title,
            status=STATUS_UNKNOWN,
        )

    async def _spot_retry_job(self) -> None:
        hours = self.config.spot_retry_hours
        if hours <= 0:
            return
        now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
        due = self.db.list_due_spot_retries(now_iso)
        if not due:
            return
        logger.info("Проверка освободившихся мест: %s", len(due))
        for retry in due:
            try:
                await self._check_spot_retry(retry.id)
            except Exception:
                logger.exception("Ошибка проверки места %s", retry.id)
                self.db.reschedule_spot_retry(
                    retry.id, hours, "внутренняя ошибка"
                )

    async def _check_spot_retry(self, retry_id: int) -> None:
        retry = self.db.get_spot_retry(retry_id)
        if retry is None or retry.status != "pending":
            return
        tg_id = retry.tg_id
        if self.db.get_user(tg_id) is None:
            self.db.set_spot_retry_status(retry_id, "cancelled")
            return

        hours = self.config.spot_retry_hours
        lesson_date = date.fromisoformat(retry.lesson_date)
        tz = self.config.tzinfo
        try:
            start_dt = lesson_start_datetime(
                lesson_date, retry.start_time, tz
            )
        except (TypeError, ValueError):
            start_dt = None
        if start_dt is not None and start_dt <= now_msk(tz):
            self.db.set_spot_retry_status(retry_id, "expired")
            await self._notify(
                tg_id,
                ui.spot_retry_expired_text(retry, "пара уже началась"),
                ui.simple_back_kb(),
            )
            return
        if not self._semester_allows(lesson_date):
            self.db.set_spot_retry_status(retry_id, "expired")
            return

        if retry.source == "plan":
            if not self.db.get_plan_enabled(tg_id):
                self.db.set_spot_retry_status(retry_id, "cancelled")
                return
            entry = self.db.get_plan_entry(
                tg_id, lesson_date.weekday(), retry.pair
            )
            if entry is None or entry.id != retry.source_id:
                self.db.set_spot_retry_status(retry_id, "cancelled")
                return
        elif retry.source == "watch":
            watch = self.db.get_watch(retry.source_id)
            if watch is None or watch.tg_id != tg_id:
                self.db.set_spot_retry_status(retry_id, "cancelled")
                return
            if watch.status == "booked":
                self.db.set_spot_retry_status(retry_id, "booked")
                return
            if watch.status == "pending":
                self.db.reschedule_spot_retry(
                    retry_id, hours, "ожидает автозапись"
                )
                return
            if watch.status in {"limit", "unknown", "expired", "cancelled"}:
                self.db.set_spot_retry_status(retry_id, "cancelled")
                return
        else:
            self.db.set_spot_retry_status(retry_id, "cancelled")
            return

        lock = self._locks.setdefault(tg_id, asyncio.Lock())
        async with lock:
            retry = self.db.get_spot_retry(retry_id)
            if retry is None or retry.status != "pending":
                return
            client = self.client_factory(tg_id)
            try:
                booked_count = await asyncio.to_thread(
                    client.count_booked_on_date, lesson_date
                )
            except AuthError:
                self.db.set_spot_retry_status(
                    retry_id, "failed", "не удалось войти"
                )
                await self._notify(
                    tg_id,
                    "🔐 <b>Наблюдение за местом остановлено</b>\n\n"
                    "Не удалось войти в журнал. Отправьте /logout и войдите заново.",
                    ui.simple_back_kb(),
                )
                return
            except JournalError:
                booked_count = 0

            try:
                if retry.source == "watch" and retry.oid:
                    info = await asyncio.to_thread(
                        client.eventinfo, retry.oid
                    )
                    lesson = self._retry_lesson(retry)
                    status, info2, message = await self._act_on_lesson(
                        client, lesson, info, booked_count
                    )
                else:
                    lessons = await asyncio.to_thread(
                        client.schedule, week_start(lesson_date)
                    )
                    pair_lessons = [
                        lesson
                        for lesson in lessons
                        if lesson.date == lesson_date
                        and lesson.pair == retry.pair
                    ]
                    if not pair_lessons:
                        self.db.reschedule_spot_retry(
                            retry_id, hours, "пары нет в расписании"
                        )
                        return
                    entry = PlanEntry(
                        id=retry.source_id,
                        tg_id=tg_id,
                        weekday=lesson_date.weekday(),
                        pair=retry.pair,
                        title=retry.title,
                        teacher=retry.teacher,
                        place=retry.place,
                        priority=0,
                        created_at="",
                        updated_at="",
                    )
                    status, info2, message = await self._try_book_section(
                        client, pair_lessons, entry, booked_count
                    )
            except AuthError:
                self.db.set_spot_retry_status(
                    retry_id, "failed", "не удалось войти"
                )
                await self._notify(
                    tg_id,
                    "🔐 <b>Наблюдение за местом остановлено</b>\n\n"
                    "Не удалось войти в журнал. Отправьте /logout и войдите заново.",
                    ui.simple_back_kb(),
                )
                return
            except JournalError as exc:
                self.db.reschedule_spot_retry(retry_id, hours, str(exc))
                return

            if status in {"booked", "dry_run"}:
                self.db.set_spot_retry_status(retry_id, status)
                if retry.source == "watch":
                    self.db.update_watch_status(retry.source_id, status)
                await self._notify(
                    tg_id,
                    ui.spot_retry_success_text(
                        retry, info2, status == "dry_run"
                    ),
                    ui.simple_back_kb(),
                )
            elif status == "already":
                self.db.set_spot_retry_status(retry_id, "booked")
                if retry.source == "watch":
                    self.db.update_watch_status(retry.source_id, "booked")
                await self._notify(
                    tg_id,
                    ui.spot_retry_already_text(retry),
                    ui.simple_back_kb(),
                )
            elif status == "limit":
                self.db.set_spot_retry_status(retry_id, "limit")
                if retry.source == "watch":
                    self.db.update_watch_status(retry.source_id, "limit")
                await self._notify(
                    tg_id,
                    ui.spot_retry_limit_text(retry),
                    ui.simple_back_kb(),
                )
            elif status == "unknown":
                self.db.set_spot_retry_status(retry_id, "unknown")
                if retry.source == "watch":
                    self.db.update_watch_status(retry.source_id, "unknown")
                await self._notify(
                    tg_id,
                    ui.spot_retry_unknown_text(retry),
                    ui.simple_back_kb(),
                )
            elif status == "full":
                self.db.reschedule_spot_retry(retry_id, hours, "нет мест")
            elif status == "not_open":
                self.db.reschedule_spot_retry(
                    retry_id, hours, "запись не открыта"
                )
            elif status == "missing":
                self.db.reschedule_spot_retry(
                    retry_id, hours, message or "секция не найдена"
                )
            else:
                self.db.reschedule_spot_retry(
                    retry_id, hours, message or "ошибка сайта"
                )

    # --- выполнение плана ----------------------------------------------

    async def _process_plan_for_user(
        self, tg_id: int, target: date, single_attempt: bool = False
    ) -> bool:
        user = self.db.get_user(tg_id)
        if user is None or not self.db.get_plan_enabled(tg_id):
            return False
        if not self._semester_allows(target):
            return False
        if not self.db.plan_entries_for_weekday(tg_id, target.weekday()):
            return False

        key = (tg_id, target)
        if key in self._plan_active:
            return False
        self._plan_active.add(key)
        try:
            lock = self._locks.get(tg_id)
            if lock is None:
                lock = asyncio.Lock()
                self._locks[tg_id] = lock
            async with lock:
                if self.db.get_user(tg_id) is None:
                    return False
                if not self.db.get_plan_enabled(tg_id):
                    return False
                entries = self.db.plan_entries_for_weekday(tg_id, target.weekday())
                if not entries:
                    return False
                await self._process_plan_locked(
                    tg_id, target, entries, single_attempt
                )
                return True
        finally:
            self._plan_active.discard(key)

    async def _plan_reminder(self) -> None:
        tz = self.config.tzinfo
        target = now_msk(tz).date() + timedelta(days=1)
        if not self._semester_allows(target):
            return
        for tg_id in self.db.list_plan_tg_ids():
            try:
                await self._remind_user(tg_id, target)
            except Exception:
                logger.exception("Ошибка напоминания по плану %s", tg_id)

    async def _remind_user(self, tg_id: int, target: date) -> None:
        if not self.db.get_plan_enabled(tg_id):
            return
        if self.db.notice_sent(tg_id, target.isoformat(), "d1_missing"):
            return
        entries = self.db.plan_entries_for_weekday(tg_id, target.weekday())
        if not entries:
            return

        lock = self._locks.setdefault(tg_id, asyncio.Lock())
        async with lock:
            if self.db.notice_sent(tg_id, target.isoformat(), "d1_missing"):
                return
            client = self.client_factory(tg_id)
            try:
                lessons = await asyncio.to_thread(client.schedule, week_start(target))
            except AuthError:
                logger.warning("Напоминание %s: не удалось войти", tg_id)
                return
            except JournalError as exc:
                logger.warning("Напоминание %s: %s", tg_id, exc)
                return

            day_lessons = [lesson for lesson in lessons if lesson.date == target]
            missing: list[tuple[PlanEntry, str]] = []
            for entry in entries:
                pair_lessons = [
                    lesson
                    for lesson in day_lessons
                    if lesson.pair == entry.pair
                ]
                if not pair_lessons:
                    missing.append((entry, "пары нет в расписании"))
                    continue
                if not entry.title:
                    continue

                found = False
                for lesson in pair_lessons[:20]:
                    try:
                        info = await asyncio.to_thread(
                            client.eventinfo, lesson.oid
                        )
                    except AuthError:
                        logger.warning("Напоминание %s: не удалось войти", tg_id)
                        return
                    except JournalError:
                        continue
                    if _section_matches(entry, info):
                        found = True
                        break
                if not found:
                    missing.append((entry, "выбранное занятие не найдено"))

            if missing:
                await self._notify(
                    tg_id,
                    ui.plan_d1_reminder_text(target, missing),
                    ui.simple_back_kb(),
                )
                self.db.mark_notice(
                    tg_id, target.isoformat(), "d1_missing"
                )

    async def _daily_digest(self) -> None:
        tz = self.config.tzinfo
        today = now_msk(tz).date()
        tomorrow = today + timedelta(days=1)
        for tg_id in self.db.list_user_ids():
            try:
                await self._digest_user(tg_id, today, tomorrow)
            except Exception:
                logger.exception("Ошибка ежедневной сводки %s", tg_id)

    async def _digest_user(
        self, tg_id: int, today: date, tomorrow: date
    ) -> None:
        if self.db.notice_sent(tg_id, today.isoformat(), "digest"):
            return

        lock = self._locks.setdefault(tg_id, asyncio.Lock())
        async with lock:
            if self.db.notice_sent(tg_id, today.isoformat(), "digest"):
                return
            client = self.client_factory(tg_id)
            try:
                summary, history = await asyncio.to_thread(client.overview)
            except AuthError:
                await self._notify(
                    tg_id,
                    "🔐 <b>Сводка недоступна</b>\n\n"
                    "Пароль изменился или сессия не создаётся. "
                    "Отправьте /logout и войдите заново.",
                    ui.simple_back_kb(),
                )
                self.db.mark_notice(tg_id, today.isoformat(), "digest")
                return
            except JournalError as exc:
                await self._notify(
                    tg_id,
                    "⚠️ <b>Не удалось получить сводку</b>\n\n"
                    + ui.esc(exc),
                    ui.simple_back_kb(),
                )
                self.db.mark_notice(tg_id, today.isoformat(), "digest")
                return

            lessons = None
            tomorrow_booked: list[LessonInfo] | None = None
            has_lessons = False
            try:
                lessons = await asyncio.to_thread(
                    client.schedule, week_start(tomorrow)
                )
            except AuthError:
                lessons = None
            except JournalError:
                lessons = None

            if lessons is not None:
                day_lessons = [
                    lesson for lesson in lessons if lesson.date == tomorrow
                ]
                has_lessons = bool(day_lessons)
                booked_lessons = [
                    lesson
                    for lesson in day_lessons
                    if lesson.status == STATUS_BOOKED
                ]
                tomorrow_booked = []
                history_by_key = {
                    (item.date, item.start): item for item in history
                }
                for lesson in booked_lessons:
                    try:
                        info = await asyncio.to_thread(
                            client.eventinfo, lesson.oid
                        )
                    except AuthError:
                        info = None
                    except JournalError:
                        info = None
                    if info is None:
                        item = history_by_key.get(
                            (lesson.date, lesson.start)
                        )
                        info = LessonInfo(
                            oid=lesson.oid,
                            title=lesson.title,
                            date=lesson.date,
                            start=lesson.start,
                            end=lesson.end,
                            teacher=item.teacher if item else "",
                            place=item.place if item else "",
                            can_book=False,
                            can_cancel=True,
                            message="",
                        )
                    tomorrow_booked.append(info)

            text = ui.daily_digest_text(
                today,
                tomorrow,
                summary,
                history,
                tomorrow_booked,
                has_lessons,
                self.config.semester_end,
            )
            threshold = self.config.credit_attended_threshold
            offer = (
                threshold > 0
                and summary.attended >= threshold
                and self.db.get_plan_enabled(tg_id)
                and not self.db.notice_sent(tg_id, "credit_offer", "plan")
            )
            if offer:
                text += "\n\n" + ui.credit_offer_text(
                    summary.attended, threshold
                )
            await self._notify(
                tg_id,
                text,
                ui.credit_offer_kb() if offer else ui.simple_back_kb(),
            )
            if offer:
                self.db.mark_notice(tg_id, "credit_offer", "plan")
            self.db.mark_notice(tg_id, today.isoformat(), "digest")

    async def _process_plan_locked(
        self,
        tg_id: int,
        target: date,
        entries: list[PlanEntry],
        single_attempt: bool,
    ) -> None:
        tz = self.config.tzinfo
        opening = lesson_open_datetime(
            target,
            self.config.booking_lead_days,
            self.config.booking_open_time,
            tz,
        )
        deadline = opening + timedelta(minutes=self.config.poll_timeout_minutes)
        if single_attempt or now_msk(tz) > deadline:
            deadline = now_msk(tz)

        client = self.client_factory(tg_id)
        booked: list[tuple[PlanEntry, LessonInfo]] = []
        already: set[int] = set()
        failed: dict[int, str] = {}
        limit_hit = False
        auth_failed = False
        no_lessons = False
        last_error = ""

        while True:
            try:
                lessons = await asyncio.to_thread(client.schedule, week_start(target))
            except AuthError:
                auth_failed = True
                break
            except JournalError as exc:
                last_error = str(exc)
                if now_msk(tz) >= deadline:
                    break
                await asyncio.sleep(RETRY_INTERVAL_SECONDS)
                continue

            if not lessons:
                if now_msk(tz) >= deadline:
                    last_error = "расписание ещё не опубликовано"
                    break
                await asyncio.sleep(RETRY_INTERVAL_SECONDS)
                continue

            day_lessons = [lesson for lesson in lessons if lesson.date == target]
            if not day_lessons:
                no_lessons = True
                break

            booked_pairs = {
                lesson.pair for lesson in day_lessons if lesson.status == STATUS_BOOKED
            }
            booked_count = len(
                [lesson for lesson in day_lessons if lesson.status == STATUS_BOOKED]
            )
            for entry in entries:
                if entry.id not in failed and entry.pair in booked_pairs:
                    already.add(entry.id)
            pending = [
                entry
                for entry in entries
                if entry.id not in failed and entry.id not in already
            ]
            if not pending:
                break
            if booked_count >= 2:
                limit_hit = True
                break

            retry = False
            for entry in pending:
                if booked_count >= 2:
                    limit_hit = True
                    break
                if entry.pair in booked_pairs:
                    already.add(entry.id)
                    continue
                pair_lessons = [
                    lesson for lesson in day_lessons if lesson.pair == entry.pair
                ]
                if not pair_lessons:
                    failed[entry.id] = "на этой паре нет занятий"
                    continue

                if entry.title:
                    status, info, message = await self._try_book_section(
                        client, pair_lessons, entry, booked_count
                    )
                else:
                    status, info, message = await self._try_book_pair(
                        client, pair_lessons, booked_count
                    )
                if status in {"booked", "dry_run"} and info is not None:
                    booked.append((entry, info))
                    booked_count += 1
                    booked_pairs.add(entry.pair)
                elif status == "already":
                    already.add(entry.id)
                    booked_pairs.add(entry.pair)
                elif status == "limit":
                    limit_hit = True
                    break
                elif status == "full":
                    failed[entry.id] = "нет мест"
                elif status == "not_open":
                    retry = True
                elif status == "missing":
                    failed[entry.id] = message or "выбранная секция не найдена"
                else:
                    last_error = message or "ошибка сайта"
                    retry = True

            if limit_hit or booked_count >= 2:
                break
            if now_msk(tz) >= deadline:
                break
            if not retry:
                break
            await asyncio.sleep(POLL_INTERVAL_SECONDS)

        if auth_failed:
            await self._notify(
                tg_id,
                "🔐 <b>План записи: не удалось войти</b>\n\n"
                "Пароль изменился или сессия не создаётся. "
                "Отправьте /logout и войдите заново.",
                ui.simple_back_kb(),
            )
            return

        retry_count = self._schedule_plan_retries(
            tg_id,
            target,
            entries,
            booked,
            already,
            failed,
            limit_hit,
            last_error,
            no_lessons,
        )
        await self._notify_plan_result(
            tg_id,
            target,
            entries,
            booked,
            already,
            failed,
            limit_hit,
            last_error,
            no_lessons,
            retry_count,
        )
        self.db.mark_notice(tg_id, target.isoformat(), "plan_daily")

    async def _act_on_lesson(
        self,
        client: JournalClient,
        lesson: Lesson,
        info: LessonInfo,
        booked_count: int,
    ) -> tuple[str, LessonInfo | None, str]:
        if info.can_cancel:
            return "already", info, ""
        if info.can_book:
            if booked_count >= 2:
                return "limit", info, "две секции"
            if self.config.dry_run:
                return "dry_run", info, ""
            try:
                result = await asyncio.to_thread(client.setsection, lesson.oid, 0)
            except AuthError:
                raise
            except JournalError as exc:
                return "error", info, str(exc)
            if result.ok:
                confirmed = None
                for _ in range(3):
                    try:
                        confirmed = await asyncio.to_thread(
                            client.eventinfo, lesson.oid
                        )
                    except AuthError:
                        raise
                    except JournalError:
                        confirmed = None
                    if confirmed is not None and confirmed.can_cancel:
                        return "booked", confirmed, ""
                    await asyncio.sleep(1)
                return "unknown", info, "сайт не подтвердил запись"
            low = result.message.lower()
            if "две секции" in low:
                return "limit", info, result.message
            return "error", info, result.message or "ошибка сайта"

        if info.message:
            low = info.message.lower()
            if "две секции" in low:
                return "limit", info, info.message
            if "нет мест" in low:
                return "full", info, info.message
            return "error", info, info.message
        return "not_open", info, ""

    async def _try_book_pair(
        self,
        client: JournalClient,
        lessons: list[Lesson],
        booked_count: int,
    ) -> tuple[str, LessonInfo | None, str]:
        available = [
            lesson for lesson in lessons if lesson.status == STATUS_AVAILABLE
        ]
        others = [
            lesson for lesson in lessons if lesson.status != STATUS_AVAILABLE
        ]
        candidates = available + others
        saw_not_open = False
        errors: list[str] = []
        checked = 0

        for lesson in candidates:
            if checked >= 6:
                break
            checked += 1
            try:
                info = await asyncio.to_thread(client.eventinfo, lesson.oid)
            except AuthError:
                raise
            except JournalError as exc:
                errors.append(str(exc))
                continue

            status, info2, message = await self._act_on_lesson(
                client, lesson, info, booked_count
            )
            if status in {"booked", "dry_run", "already", "limit", "unknown"}:
                return status, info2, message
            if status == "full":
                continue
            if status == "not_open":
                saw_not_open = True
                if available and checked >= 2:
                    break
                continue
            errors.append(message)

        if saw_not_open:
            return "not_open", None, ""
        if errors:
            return "error", None, errors[-1]
        return "full", None, "нет мест"

    async def _try_book_section(
        self,
        client: JournalClient,
        lessons: list[Lesson],
        entry: PlanEntry,
        booked_count: int,
    ) -> tuple[str, LessonInfo | None, str]:
        matches: list[tuple[Lesson, LessonInfo]] = []
        errors: list[str] = []
        checked = 0

        for lesson in lessons:
            if checked >= 20:
                break
            checked += 1
            try:
                info = await asyncio.to_thread(client.eventinfo, lesson.oid)
            except AuthError:
                raise
            except JournalError as exc:
                errors.append(str(exc))
                continue
            if _section_matches(entry, info):
                matches.append((lesson, info))

        if not matches:
            if errors:
                return "error", None, errors[-1]
            return "missing", None, "выбранная секция не найдена"

        saw_not_open = False
        for lesson, info in matches:
            status, info2, message = await self._act_on_lesson(
                client, lesson, info, booked_count
            )
            if status in {
                "booked",
                "dry_run",
                "already",
                "limit",
                "full",
                "unknown",
            }:
                return status, info2, message
            if status == "not_open":
                saw_not_open = True
                continue
            errors.append(message)

        if saw_not_open:
            return "not_open", None, ""
        if errors:
            return "error", None, errors[-1]
        return "missing", None, "выбранная секция не найдена"

    def _retry_note(self, created: bool) -> str:
        if not created:
            return ""
        return (
            "\n\n⏳ Буду проверять, не освободилось ли место, "
            f"раз в {self.config.spot_retry_hours} ч."
        )

    def _add_spot_retry(
        self,
        tg_id: int,
        source: str,
        source_id: int,
        oid: str,
        lesson_date: str,
        start_time: str,
        end_time: str,
        pair: int,
        title: str,
        teacher: str,
        place: str,
        last_error: str = "",
    ) -> bool:
        if self.config.spot_retry_hours <= 0:
            return False
        existing = self.db.get_spot_retry_by_source(
            tg_id, source, source_id, lesson_date, pair
        )
        if existing is not None:
            return False
        self.db.add_spot_retry(
            tg_id=tg_id,
            source=source,
            source_id=source_id,
            oid=oid,
            lesson_date=lesson_date,
            start_time=start_time,
            end_time=end_time,
            pair=pair,
            title=title,
            teacher=teacher,
            place=place,
            hours=self.config.spot_retry_hours,
            last_error=last_error,
        )
        return True

    def _add_watch_retry(self, watch: Watch, reason: str) -> bool:
        return self._add_spot_retry(
            tg_id=watch.tg_id,
            source="watch",
            source_id=watch.id,
            oid=watch.oid,
            lesson_date=watch.lesson_date,
            start_time=watch.start_time,
            end_time=watch.end_time,
            pair=watch.pair,
            title=watch.title,
            teacher=watch.teacher,
            place=watch.place,
            last_error=reason,
        )

    def _schedule_plan_retries(
        self,
        tg_id: int,
        target: date,
        entries: list[PlanEntry],
        booked: list[tuple[PlanEntry, LessonInfo]],
        already: set[int],
        failed: dict[int, str],
        limit_hit: bool,
        last_error: str,
        no_lessons: bool,
    ) -> int:
        if self.config.spot_retry_hours <= 0 or no_lessons or limit_hit:
            return 0
        booked_ids = {entry.id for entry, _info in booked}
        if len(booked) + len(already) >= 2:
            return 0

        created = 0
        for entry in entries:
            if entry.id in booked_ids or entry.id in already:
                continue
            reason = failed.get(entry.id)
            if reason is None:
                reason = last_error or "запись не открылась"
            low = reason.lower()
            if "нет занятий" in low or "не найдена" in low or "лимит" in low:
                continue
            start, end = PAIR_TIMES.get(entry.pair, ("", ""))
            if self._add_spot_retry(
                tg_id=tg_id,
                source="plan",
                source_id=entry.id,
                oid="",
                lesson_date=target.isoformat(),
                start_time=start,
                end_time=end,
                pair=entry.pair,
                title=entry.title,
                teacher=entry.teacher,
                place=entry.place,
                last_error=reason,
            ):
                created += 1
        return created

    async def _notify_plan_result(
        self,
        tg_id: int,
        target: date,
        entries: list[PlanEntry],
        booked: list[tuple[PlanEntry, LessonInfo]],
        already: set[int],
        failed: dict[int, str],
        limit_hit: bool,
        last_error: str,
        no_lessons: bool,
        retry_count: int = 0,
    ) -> None:
        booked_ids = {entry.id for entry, _info in booked}
        missing = [
            entry
            for entry in entries
            if entry.id not in booked_ids and entry.id not in already
        ]

        if not booked and not missing and not limit_hit:
            return

        lines = [
            "<b>🗓 План записи</b>",
            f"📅 {target:%d.%m.%Y} · {ui.WEEKDAYS_FULL[target.weekday()]}",
            "",
        ]
        if not booked:
            lines[0] = "⚠️ <b>План записи: не удалось</b>"

        if booked:
            if self.config.dry_run:
                lines.append("🧪 <b>Тестовый режим: записал бы:</b>")
            else:
                lines.append("✅ <b>Записано по плану:</b>")
            for entry, info in booked:
                lines.append(
                    f"• {entry.pair} пара · {info.start}–{info.end} — "
                    f"{ui.esc(info.title)}"
                )
                details: list[str] = []
                if info.teacher:
                    details.append(ui.short_name(info.teacher))
                if info.place:
                    details.append(info.place)
                if details:
                    lines.append("  " + " · ".join(details))

        if already:
            lines.append("")
            already_labels = []
            for entry in entries:
                if entry.id not in already:
                    continue
                label = f"{entry.pair} пара"
                if entry.title:
                    label += f" · {entry.title}"
                already_labels.append(label)
            lines.append("ℹ️ Уже есть запись на это время: " + ", ".join(already_labels))

        if missing:
            lines.append("")
            lines.append("⚠️ <b>Не удалось:</b>")
            for entry in missing:
                label = f"{entry.pair} пара"
                if entry.title:
                    label += f" · {ui.esc(entry.title)}"
                if no_lessons:
                    reason = "в этот день занятий нет"
                elif entry.id in failed:
                    reason = failed[entry.id]
                elif limit_hit or len(booked) + len(already) >= 2:
                    reason = "лимит 2 секции в день"
                elif last_error:
                    reason = last_error
                else:
                    reason = "запись не открылась"
                lines.append(f"• {label} — {ui.esc(reason)}")

        if limit_hit and booked:
            lines.append("")
            lines.append("⚠️ Достигнут лимит 2 секции в день.")

        if retry_count:
            lines.append("")
            lines.append(
                "⏳ Буду проверять, не освободилось ли место, "
                f"раз в {self.config.spot_retry_hours} ч."
            )

        await self._notify(tg_id, "\n".join(lines), ui.simple_back_kb())

    # --- уведомления ---------------------------------------------------

    def _lesson_header(self, watch: Watch) -> str:
        lesson_date = date.fromisoformat(watch.lesson_date)
        lines = [
            f"🏋️ <b>{ui.esc(watch.title)}</b>",
            f"📅 {lesson_date:%d.%m.%Y} · {watch.start_time}–{watch.end_time}",
        ]
        if watch.teacher:
            lines.append(f"👤 {ui.esc(watch.teacher)}")
        if watch.place:
            lines.append(f"📍 {ui.esc(watch.place)}")
        return "\n".join(lines)

    async def _limit_notification(self, watch: Watch) -> None:
        lesson_date = date.fromisoformat(watch.lesson_date)
        await self._notify(
            watch.tg_id,
            "⚠️ <b>Лимит: 2 секции в день</b>\n\n"
            + self._lesson_header(watch)
            + "\n\nНа этот день уже есть 2 записи, сайт не разрешает третью. "
            "Бот не стал отменять существующие записи.\n\n"
            "Если нужна эта секция — откройте «Мои записи», отмените одну "
            "и запишитесь вручную.",
            ui.after_booking_kb(week_start(lesson_date)),
        )

    async def _notify(self, tg_id: int, text: str, keyboard=None) -> None:
        try:
            await self.bot.send_message(tg_id, text, reply_markup=keyboard)
        except TelegramAPIError as exc:
            logger.warning("Не удалось отправить уведомление %s: %s", tg_id, exc)
        except Exception:
            logger.exception("Ошибка отправки уведомления %s", tg_id)
