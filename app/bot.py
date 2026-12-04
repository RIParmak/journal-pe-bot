"""Telegram-бот: вход, расписание, запись и автозапись."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from dataclasses import replace
from datetime import date, timedelta

from aiogram import Bot, F, Router
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command, CommandStart, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import (
    BotCommand,
    CallbackQuery,
    ErrorEvent,
    Message,
    ReplyKeyboardMarkup,
    ReplyKeyboardRemove,
)
from apscheduler.schedulers.asyncio import AsyncIOScheduler

from . import ui
from .booking import BookingManager
from .config import Config
from .crypto import SecretBox
from .db import Database, User, Watch
from .journal import PAIR_TIMES, AuthError, JournalClient, JournalError, LessonInfo, pair_for_time
from .timeutils import lesson_open_datetime, lesson_start_datetime, now_msk, week_start

logger = logging.getLogger(__name__)


def _norm_text(value: str) -> str:
    return " ".join((value or "").split()).casefold()


class Login(StatesGroup):
    login = State()
    password = State()


class BotApp:
    def __init__(
        self,
        config: Config,
        db: Database,
        box: SecretBox,
        bot: Bot,
        scheduler: AsyncIOScheduler,
    ) -> None:
        self.config = config
        self.db = db
        self.box = box
        self.bot = bot
        self.scheduler = scheduler
        self._clients: dict[int, JournalClient] = {}
        self._client_keys: dict[int, tuple[str, str]] = {}
        self._plan_sections_cache: dict[
            tuple[int, int, int], tuple[float, date, list[LessonInfo]]
        ] = {}
        self.booking = BookingManager(bot, db, config, scheduler, self.get_client)

        self.router = Router()
        self.router.message.filter(F.chat.type == ChatType.PRIVATE)
        self.router.callback_query.filter(F.message.chat.type == ChatType.PRIVATE)
        self._register()

    # --- клиенты -------------------------------------------------------

    def get_client(self, tg_id: int) -> JournalClient:
        user = self.db.get_user(tg_id)
        if user is None:
            raise AuthError("Аккаунт не найден. Отправьте /start.")
        key = (user.login, user.password_enc)
        client = self._clients.get(tg_id)
        if client is None or self._client_keys.get(tg_id) != key:
            password = self.box.decrypt(user.password_enc)
            client = JournalClient(
                user.login,
                password,
                base_url=self.config.base_url,
                timeout=self.config.request_timeout,
            )
            self._clients[tg_id] = client
            self._client_keys[tg_id] = key
        return client

    def drop_client(self, tg_id: int) -> None:
        self._clients.pop(tg_id, None)
        self._client_keys.pop(tg_id, None)
        self._plan_sections_cache.clear()

    # --- жизненный цикл ------------------------------------------------

    async def on_startup(self) -> None:
        if not self.scheduler.running:
            self.scheduler.start()
        self.booking.load_pending()
        self.booking.load_plans()
        try:
            await self.bot.set_my_commands(
                [
                    BotCommand(command="schedule", description="Расписание на неделю"),
                    BotCommand(command="tomorrow", description="Расписание на завтра"),
                    BotCommand(command="my", description="Мои записи"),
                    BotCommand(command="plan", description="План автозаписи"),
                    BotCommand(command="watch", description="Разовые автозаписи"),
                    BotCommand(command="help", description="Помощь"),
                    BotCommand(command="logout", description="Удалить аккаунт"),
                ]
            )
        except TelegramAPIError:
            logger.warning("Не удалось установить команды бота", exc_info=True)

    async def on_shutdown(self) -> None:
        try:
            self.scheduler.shutdown(wait=False)
        except Exception:
            pass

    async def on_error(self, event: ErrorEvent) -> None:
        logger.error("Ошибка обработчика", exc_info=event.exception)
        try:
            if event.update.message is not None:
                await event.update.message.answer(
                    "⚠️ Внутренняя ошибка. Попробуйте ещё раз или отправьте /start."
                )
            elif event.update.callback_query is not None and event.update.callback_query.message:
                await event.update.callback_query.message.answer(
                    "⚠️ Внутренняя ошибка. Попробуйте ещё раз."
                )
        except TelegramAPIError:
            pass

    # --- регистрация ---------------------------------------------------

    def _register(self) -> None:
        router = self.router
        router.message.register(self.cmd_start, CommandStart())
        router.message.register(self.cmd_cancel, Command("cancel"))
        router.message.register(self.cmd_help, Command("help"))
        router.message.register(self.cmd_schedule, Command("schedule"))
        router.message.register(self.cmd_tomorrow, Command("tomorrow"))
        router.message.register(self.cmd_my, Command("my"))
        router.message.register(self.cmd_plan, Command("plan"))
        router.message.register(self.cmd_watch, Command("watch"))
        router.message.register(self.cmd_logout, Command("logout"))

        router.message.register(self.on_login, StateFilter(Login.login))
        router.message.register(self.on_password, StateFilter(Login.password))

        router.message.register(self.on_menu_schedule, StateFilter(None), F.text == ui.MENU_SCHEDULE)
        router.message.register(self.on_menu_tomorrow, StateFilter(None), F.text == ui.MENU_TOMORROW)
        router.message.register(self.on_menu_my, StateFilter(None), F.text == ui.MENU_MY)
        router.message.register(self.on_menu_plan, StateFilter(None), F.text == ui.MENU_PLAN)
        router.message.register(self.on_menu_watch, StateFilter(None), F.text == ui.MENU_WATCH)
        router.message.register(self.on_menu_help, StateFilter(None), F.text == ui.MENU_HELP)

        router.callback_query.register(self.cb_week, F.data.startswith("w:"))
        router.callback_query.register(self.cb_day, F.data.startswith("d:"))
        router.callback_query.register(self.cb_slot, F.data.startswith("s:"))
        router.callback_query.register(self.cb_lesson, F.data.startswith("l:"))
        router.callback_query.register(self.cb_book_confirm, F.data.startswith("b:"))
        router.callback_query.register(self.cb_book_do, F.data.startswith("B:"))
        router.callback_query.register(self.cb_cancel_confirm, F.data.startswith("c:"))
        router.callback_query.register(self.cb_cancel_do, F.data.startswith("C:"))
        router.callback_query.register(self.cb_watch_add, F.data.startswith("a:"))
        router.callback_query.register(self.cb_watch_remove, F.data.startswith("x:"))
        router.callback_query.register(self.cb_watch_remove_list, F.data.startswith("X:"))
        router.callback_query.register(self.cb_spot_retry_remove, F.data.startswith("R:"))
        router.callback_query.register(self.cb_my, F.data == "m")
        router.callback_query.register(self.cb_watchlist, F.data == "v")
        router.callback_query.register(self.cb_plan, F.data == "p:back")
        router.callback_query.register(self.cb_plan_add, F.data == "p:add")
        router.callback_query.register(self.cb_plan_day, F.data.startswith("p:day:"))
        router.callback_query.register(self.cb_plan_pair, F.data.startswith("p:pair:"))
        router.callback_query.register(self.cb_plan_section, F.data.startswith("p:sec:"))
        router.callback_query.register(self.cb_plan_delete, F.data == "p:del")
        router.callback_query.register(self.cb_plan_remove, F.data.startswith("p:rm:"))
        router.callback_query.register(self.cb_plan_toggle, F.data == "p:toggle")
        router.callback_query.register(self.cb_credit_off, F.data == "cr:off")
        router.callback_query.register(self.cb_credit_keep, F.data == "cr:keep")
        router.callback_query.register(self.cb_home, F.data == "h")
        router.callback_query.register(self.cb_logout, F.data == "logout")
        router.callback_query.register(self.cb_logout_yes, F.data == "L:yes")
        router.callback_query.register(self.cb_noop, F.data == "noop")

        router.message.register(self.on_unknown, StateFilter(None))

    # --- вспомогательные ----------------------------------------------

    def _current_monday(self) -> date:
        return week_start(now_msk(self.config.tzinfo).date())

    def _open_dt(self, day: date):
        return lesson_open_datetime(
            day,
            self.config.booking_lead_days,
            self.config.booking_open_time,
            self.config.tzinfo,
        )

    def _track_screen(self, message: Message | None, is_menu: bool = False) -> None:
        if message is None:
            return
        chat = getattr(message, "chat", None)
        message_id = getattr(message, "message_id", None)
        if chat is None or not message_id:
            return
        if is_menu:
            self.db.set_menu_message(chat.id, int(message_id))
        else:
            self.db.set_screen_message(chat.id, int(message_id))

    async def _send_screen(
        self, message: Message, text: str, keyboard=None
    ) -> Message | None:
        tg_id = message.chat.id
        is_menu = isinstance(keyboard, ReplyKeyboardMarkup)
        previous_screen = self.db.get_screen_message(tg_id)
        previous_menu = self.db.get_menu_message(tg_id) if is_menu else None
        try:
            sent = await message.answer(text, reply_markup=keyboard)
        except TelegramAPIError:
            return None
        self._track_screen(sent, is_menu=is_menu)
        stale: list[int] = []
        if previous_screen is not None and previous_screen != sent.message_id:
            stale.append(previous_screen)
        if previous_menu is not None and previous_menu != sent.message_id:
            stale.append(previous_menu)
        for stale_id in dict.fromkeys(stale):
            try:
                await self.bot.delete_message(tg_id, stale_id)
            except TelegramAPIError:
                pass
        if message.from_user is not None and not message.from_user.is_bot:
            try:
                await message.delete()
            except TelegramAPIError:
                pass
        return sent

    async def _safe_edit(self, message: Message | None, text: str, keyboard=None) -> None:
        if message is None:
            return
        try:
            await message.edit_text(text, reply_markup=keyboard)
            self._track_screen(message)
        except TelegramBadRequest as exc:
            if "message is not modified" in str(exc):
                self._track_screen(message)
                return
            try:
                sent = await message.answer(text, reply_markup=keyboard)
                self._track_screen(sent)
            except TelegramAPIError:
                pass
        except TelegramAPIError:
            pass

    async def _require_user_message(self, message: Message) -> User | None:
        user = self.db.get_user(message.from_user.id)
        if user is None:
            await self._send_screen(
                message,
                "Сначала войдите в аккаунт: /start",
                ReplyKeyboardRemove(),
            )
        return user

    async def _require_user_cb(self, callback: CallbackQuery) -> User | None:
        user = self.db.get_user(callback.from_user.id)
        if user is None:
            await self._safe_edit(
                callback.message,
                "Сначала войдите в аккаунт: /start",
            )
        return user

    async def _journal_fail(self, target: Message | CallbackQuery, exc: Exception) -> None:
        if isinstance(exc, AuthError):
            text = (
                "🔐 <b>Не удалось войти в журнал</b>\n\n"
                "Пароль изменился или сессия истекла. "
                "Отправьте /logout и войдите заново."
            )
        else:
            text = f"⚠️ <b>Ошибка</b>\n\n{ui.esc(str(exc))}"
        if isinstance(target, CallbackQuery):
            await self._safe_edit(target.message, text, ui.simple_back_kb())
        else:
            await self._send_screen(target, text, ui.simple_back_kb())

    async def _send_menu(self, message: Message, login: str) -> None:
        await self._send_screen(
            message,
            ui.main_menu_text(login, self.config.dry_run),
            ui.main_menu_kb(),
        )

    @staticmethod
    def _parse_lesson_cb(data: str) -> tuple[str, date, int]:
        parts = data.split(":")
        if len(parts) != 4:
            raise ValueError("bad callback")
        return parts[1], date.fromisoformat(parts[2]), int(parts[3])

    # --- команды и вход ------------------------------------------------

    async def cmd_start(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        user = self.db.get_user(message.from_user.id)
        if user is not None:
            await self._send_menu(message, user.login)
            return
        await state.set_state(Login.login)
        await self._send_screen(
            message,
            "<b>🔐 Вход в journal.unn.ru</b>\n\n"
            "Введите логин (номер зачётки), например <code>s12345678</code>.\n\n"
            "Пароль будет запрошен следующим шагом и удалён из чата сразу "
            "после прочтения.",
            ReplyKeyboardRemove(),
        )

    async def cmd_cancel(self, message: Message, state: FSMContext) -> None:
        await state.clear()
        user = self.db.get_user(message.from_user.id)
        if user is not None:
            await self._send_screen(
                message, "Действие отменено.", ui.main_menu_kb()
            )
        else:
            await self._send_screen(
                message, "Ввод отменён. Чтобы войти, отправьте /start."
            )

    async def cmd_help(self, message: Message) -> None:
        user = self.db.get_user(message.from_user.id)
        await self._send_screen(
            message,
            ui.help_text(),
            ui.main_menu_kb() if user is not None else None,
        )

    async def on_login(self, message: Message, state: FSMContext) -> None:
        text = (message.text or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{3,50}", text):
            await self._send_screen(
                message,
                "Логин должен состоять из латинских букв, цифр, точки, дефиса "
                "или подчёркивания (3–50 символов). Попробуйте ещё раз:",
            )
            return
        await state.update_data(login=text)
        await state.set_state(Login.password)
        await self._send_screen(
            message,
            "🔑 Введите пароль.\n\n"
            "Сообщение с паролем будет сразу удалено из чата.",
        )

    async def on_password(self, message: Message, state: FSMContext) -> None:
        password = message.text or ""
        try:
            await message.delete()
        except TelegramAPIError:
            pass

        data = await state.get_data()
        login = data.get("login")
        if not login:
            await state.clear()
            await self._send_screen(message, "Начните заново: /start")
            return
        if not password:
            await self._send_screen(
                message, "Пароль не распознан. Введите его текстом."
            )
            return

        status = await self._send_screen(message, "⏳ Проверяю вход...")
        if status is None:
            return
        client = JournalClient(
            login,
            password,
            base_url=self.config.base_url,
            timeout=self.config.request_timeout,
        )
        try:
            await asyncio.to_thread(client.login)
        except AuthError:
            await state.set_state(Login.login)
            await status.edit_text(
                "❌ Не удалось войти. Проверьте логин и пароль.\n\n"
                "Введите логин заново:"
            )
            return
        except JournalError as exc:
            await status.edit_text(
                f"⚠️ Ошибка связи с сайтом: {ui.esc(str(exc))}\n\n"
                "Попробуйте ввести пароль ещё раз."
            )
            return

        encrypted = self.box.encrypt(password)
        self.db.upsert_user(message.from_user.id, login, encrypted)
        self._clients[message.from_user.id] = client
        self._client_keys[message.from_user.id] = (login, encrypted)
        await state.clear()
        await status.edit_text("✅ Вход выполнен.")
        await self._send_menu(message, login)

    # --- расписание ----------------------------------------------------

    async def cmd_schedule(self, message: Message, state: FSMContext) -> None:
        if await state.get_state() is not None:
            await self._send_screen(
                message, "Сначала завершите вход или отправьте /cancel."
            )
            return
        user = await self._require_user_message(message)
        if user is None:
            return
        await self._send_week(message, self._current_monday())

    async def cmd_tomorrow(self, message: Message, state: FSMContext) -> None:
        if await state.get_state() is not None:
            await self._send_screen(
                message, "Сначала завершите вход или отправьте /cancel."
            )
            return
        user = await self._require_user_message(message)
        if user is None:
            return
        tomorrow = now_msk(self.config.tzinfo).date() + timedelta(days=1)
        await self._send_day(message, tomorrow)

    async def on_menu_schedule(self, message: Message) -> None:
        user = await self._require_user_message(message)
        if user is None:
            return
        await self._send_week(message, self._current_monday())

    async def on_menu_tomorrow(self, message: Message) -> None:
        user = await self._require_user_message(message)
        if user is None:
            return
        tomorrow = now_msk(self.config.tzinfo).date() + timedelta(days=1)
        await self._send_day(message, tomorrow)

    async def _send_week(self, message: Message, monday: date) -> None:
        try:
            client = self.get_client(message.from_user.id)
            lessons = await asyncio.to_thread(client.schedule, monday)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(message, exc)
            return
        await self._send_screen(
            message,
            ui.week_text(monday, lessons),
            ui.week_kb(monday, lessons, self._current_monday()),
        )

    async def _send_day(self, message: Message, day: date) -> None:
        try:
            client = self.get_client(message.from_user.id)
            lessons = await asyncio.to_thread(client.schedule, week_start(day))
        except (AuthError, JournalError) as exc:
            await self._journal_fail(message, exc)
            return
        day_lessons = [lesson for lesson in lessons if lesson.date == day]
        await self._send_screen(
            message,
            ui.day_text(day, day_lessons),
            ui.day_kb(day, day_lessons),
        )

    async def cb_week(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        try:
            monday = date.fromisoformat(callback.data.split(":", 1)[1])
        except (ValueError, IndexError):
            return
        try:
            client = self.get_client(callback.from_user.id)
            lessons = await asyncio.to_thread(client.schedule, monday)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return
        await self._safe_edit(
            callback.message,
            ui.week_text(monday, lessons),
            ui.week_kb(monday, lessons, self._current_monday()),
        )

    async def cb_day(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        try:
            day = date.fromisoformat(callback.data.split(":", 1)[1])
        except (ValueError, IndexError):
            return
        try:
            client = self.get_client(callback.from_user.id)
            lessons = await asyncio.to_thread(client.schedule, week_start(day))
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return
        day_lessons = [lesson for lesson in lessons if lesson.date == day]
        await self._safe_edit(
            callback.message,
            ui.day_text(day, day_lessons),
            ui.day_kb(day, day_lessons),
        )

    async def cb_slot(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        parts = callback.data.split(":")
        if len(parts) != 3:
            return
        try:
            day = date.fromisoformat(parts[1])
            pair = int(parts[2])
        except ValueError:
            return
        try:
            client = self.get_client(callback.from_user.id)
            lessons = await asyncio.to_thread(client.schedule, week_start(day))
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return
        slot_lessons = [
            lesson for lesson in lessons if lesson.date == day and lesson.pair == pair
        ]
        if not slot_lessons:
            await self._safe_edit(
                callback.message,
                "Занятия не найдены — возможно, расписание обновилось.",
                ui.simple_back_kb(),
            )
            return
        infos = []
        try:
            for lesson in slot_lessons:
                try:
                    infos.append(await asyncio.to_thread(client.eventinfo, lesson.oid))
                except AuthError:
                    raise
                except JournalError:
                    infos.append(None)
        except AuthError as exc:
            await self._journal_fail(callback, exc)
            return
        await self._safe_edit(
            callback.message,
            ui.slot_text(day, pair, slot_lessons, infos),
            ui.slot_kb(day, pair, slot_lessons, infos),
        )

    async def cb_lesson(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        try:
            oid, day, pair = self._parse_lesson_cb(callback.data)
        except (ValueError, IndexError):
            return
        try:
            client = self.get_client(callback.from_user.id)
            info = await asyncio.to_thread(client.eventinfo, oid)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return
        watch = self.db.get_watch_by_oid(callback.from_user.id, oid)
        open_dt = self._open_dt(info.date or day) if watch else None
        await self._safe_edit(
            callback.message,
            ui.lesson_text(info, day, pair, watch, open_dt),
            ui.lesson_kb(info, day, pair, watch),
        )

    # --- запись и отмена ----------------------------------------------

    def _summary(self, info: LessonInfo, day: date, pair: int) -> str:
        lesson_date = info.date or day
        start = info.start or PAIR_TIMES.get(pair, ("", ""))[0]
        end = info.end or PAIR_TIMES.get(pair, ("", ""))[1]
        lines = [
            f"🏋️ <b>{ui.esc(info.title)}</b>",
            f"📅 {lesson_date:%d.%m.%Y} · {start}–{end}",
        ]
        if info.teacher:
            lines.append(f"👤 {ui.esc(info.teacher)}")
        if info.place:
            lines.append(f"📍 {ui.esc(info.place)}")
        return "\n".join(lines)

    async def cb_book_confirm(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        try:
            oid, day, pair = self._parse_lesson_cb(callback.data)
        except (ValueError, IndexError):
            return
        try:
            client = self.get_client(callback.from_user.id)
            info = await asyncio.to_thread(client.eventinfo, oid)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return
        watch = self.db.get_watch_by_oid(callback.from_user.id, oid)
        open_dt = self._open_dt(info.date or day) if watch else None
        if info.can_book:
            await self._safe_edit(
                callback.message,
                ui.book_confirm_text(info, day, pair),
                ui.book_confirm_kb(oid, day, pair),
            )
        else:
            await self._safe_edit(
                callback.message,
                ui.lesson_text(info, day, pair, watch, open_dt),
                ui.lesson_kb(info, day, pair, watch),
            )

    async def cb_book_do(self, callback: CallbackQuery) -> None:
        await callback.answer("Записываю...")
        if await self._require_user_cb(callback) is None:
            return
        try:
            oid, day, pair = self._parse_lesson_cb(callback.data)
        except (ValueError, IndexError):
            return
        await self._do_book(callback, oid, day, pair)

    async def _verify(
        self, client: JournalClient, oid: str, want_cancel: bool
    ) -> LessonInfo | None:
        info = None
        for attempt in range(3):
            try:
                info = await asyncio.to_thread(client.eventinfo, oid)
            except JournalError:
                info = None
            if info is not None and info.can_cancel == want_cancel:
                return info
            if attempt < 2:
                await asyncio.sleep(1)
        return info

    async def _do_book(
        self, callback: CallbackQuery, oid: str, day: date, pair: int
    ) -> None:
        tg_id = callback.from_user.id
        try:
            client = self.get_client(tg_id)
            info = await asyncio.to_thread(client.eventinfo, oid)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return

        watch = self.db.get_watch_by_oid(tg_id, oid)
        open_dt = self._open_dt(info.date or day) if watch else None
        if not info.can_book:
            await self._safe_edit(
                callback.message,
                ui.lesson_text(info, day, pair, watch, open_dt),
                ui.lesson_kb(info, day, pair, watch),
            )
            return

        try:
            booked = await asyncio.to_thread(
                client.count_booked_on_date, info.date or day
            )
        except AuthError as exc:
            await self._journal_fail(callback, exc)
            return
        except JournalError:
            booked = 0

        if booked >= 2:
            await self._safe_edit(
                callback.message,
                "⚠️ <b>Лимит: 2 секции в день</b>\n\n"
                + self._summary(info, day, pair)
                + f"\n\nНа {day:%d.%m.%Y} уже 2 записи. Сайт не разрешит третью. "
                "Отмените одну запись в «Мои записи».",
                ui.after_booking_kb(week_start(day)),
            )
            return

        if self.config.dry_run:
            await self._safe_edit(
                callback.message,
                "🧪 <b>Тестовый режим (DRY_RUN=1)</b>\n\n"
                + self._summary(info, day, pair)
                + "\n\nРеальная запись не отправлена. Чтобы включить запись, "
                "установите DRY_RUN=0 в .env и перезапустите бота.",
                ui.after_booking_kb(week_start(day)),
            )
            return

        try:
            result = await asyncio.to_thread(client.setsection, oid, 0)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return

        if not result.ok:
            await self._safe_edit(
                callback.message,
                "❌ <b>Не удалось записаться</b>\n\n"
                + self._summary(info, day, pair)
                + f"\n\nОтвет сайта: {ui.esc(result.message)}",
                ui.after_booking_kb(week_start(day)),
            )
            return

        confirmed = await self._verify(client, oid, True)

        if confirmed is not None and confirmed.can_cancel:
            if watch is not None:
                self.booking.cancel_watch(watch)
                self.db.update_watch_status(watch.id, "booked")
            await self._safe_edit(
                callback.message,
                "✅ <b>Вы записаны!</b>\n\n"
                + self._summary(confirmed, day, pair)
                + "\n\nЗапись подтверждена на сайте.",
                ui.after_booking_kb(week_start(day)),
            )
        elif confirmed is None:
            await self._safe_edit(
                callback.message,
                "⚠️ <b>Запись отправлена, но проверить не удалось</b>\n\n"
                + self._summary(info, day, pair)
                + "\n\nСайт ответил «Успешно добавлено», но карточка занятия "
                "не загрузилась. Откройте «Мои записи» и проверьте вручную.",
                ui.after_booking_kb(week_start(day)),
            )
        else:
            await self._safe_edit(
                callback.message,
                "⚠️ <b>Запись отправлена, но не подтверждена</b>\n\n"
                + self._summary(info, day, pair)
                + "\n\nСайт ответил «Успешно добавлено», но проверка не показала "
                "запись. Откройте «Мои записи» и проверьте вручную.",
                ui.after_booking_kb(week_start(day)),
            )

    async def cb_cancel_confirm(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        try:
            oid, day, pair = self._parse_lesson_cb(callback.data)
        except (ValueError, IndexError):
            return
        try:
            client = self.get_client(callback.from_user.id)
            info = await asyncio.to_thread(client.eventinfo, oid)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return
        watch = self.db.get_watch_by_oid(callback.from_user.id, oid)
        open_dt = self._open_dt(info.date or day) if watch else None
        if info.can_cancel:
            await self._safe_edit(
                callback.message,
                ui.cancel_confirm_text(info, day, pair),
                ui.cancel_confirm_kb(oid, day, pair),
            )
        else:
            await self._safe_edit(
                callback.message,
                ui.lesson_text(info, day, pair, watch, open_dt),
                ui.lesson_kb(info, day, pair, watch),
            )

    async def cb_cancel_do(self, callback: CallbackQuery) -> None:
        await callback.answer("Отменяю...")
        if await self._require_user_cb(callback) is None:
            return
        try:
            oid, day, pair = self._parse_lesson_cb(callback.data)
        except (ValueError, IndexError):
            return
        tg_id = callback.from_user.id
        try:
            client = self.get_client(tg_id)
            info = await asyncio.to_thread(client.eventinfo, oid)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return

        if not info.can_cancel:
            await self._safe_edit(
                callback.message,
                "ℹ️ Эта запись уже отменена.\n\n" + ui.lesson_text(info, day, pair),
                ui.lesson_kb(info, day, pair, None),
            )
            return

        if self.config.dry_run:
            await self._safe_edit(
                callback.message,
                "🧪 <b>Тестовый режим (DRY_RUN=1)</b>\n\n"
                + self._summary(info, day, pair)
                + "\n\nРеальная отмена не отправлена.",
                ui.after_booking_kb(week_start(day)),
            )
            return

        try:
            result = await asyncio.to_thread(client.setsection, oid, 1)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return

        if not result.ok:
            await self._safe_edit(
                callback.message,
                "❌ <b>Не удалось отменить запись</b>\n\n"
                + self._summary(info, day, pair)
                + f"\n\nОтвет сайта: {ui.esc(result.message)}",
                ui.after_booking_kb(week_start(day)),
            )
            return

        confirmed = await self._verify(client, oid, False)

        watch = self.db.get_watch_by_oid(tg_id, oid)
        if watch is not None:
            self.booking.cancel_watch(watch)
            if watch.status == "pending":
                self.db.delete_watch(watch.id)
            else:
                self.db.update_watch_status(watch.id, "canceled")

        if confirmed is not None and not confirmed.can_cancel:
            await self._safe_edit(
                callback.message,
                "✅ <b>Запись отменена</b>\n\n"
                + self._summary(confirmed, day, pair)
                + "\n\nПри необходимости можно записаться снова.",
                ui.after_booking_kb(week_start(day)),
            )
        elif confirmed is None:
            await self._safe_edit(
                callback.message,
                "⚠️ <b>Отмена отправлена, но проверить не удалось</b>\n\n"
                + self._summary(info, day, pair)
                + "\n\nСайт ответил «Успешно удалено», но карточка занятия "
                "не загрузилась. Откройте «Мои записи» и проверьте вручную.",
                ui.after_booking_kb(week_start(day)),
            )
        else:
            await self._safe_edit(
                callback.message,
                "⚠️ <b>Отмена отправлена, но запись всё ещё видна</b>\n\n"
                + self._summary(info, day, pair)
                + "\n\nСайт ответил «Успешно удалено», но проверка показывает "
                "запись. Откройте «Мои записи» и проверьте вручную.",
                ui.after_booking_kb(week_start(day)),
            )

    # --- автозаписи ----------------------------------------------------

    async def cb_watch_add(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        try:
            oid, day, pair = self._parse_lesson_cb(callback.data)
        except (ValueError, IndexError):
            return
        tg_id = callback.from_user.id
        try:
            client = self.get_client(tg_id)
            info = await asyncio.to_thread(client.eventinfo, oid)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return

        watch = self.db.get_watch_by_oid(tg_id, oid)
        open_dt = self._open_dt(info.date or day) if watch else None
        if info.can_cancel or info.can_book or info.message or ui.is_past(info, day):
            await self._safe_edit(
                callback.message,
                ui.lesson_text(info, day, pair, watch, open_dt),
                ui.lesson_kb(info, day, pair, watch),
            )
            return

        lesson_date = info.date or day
        start = info.start or PAIR_TIMES.get(pair, ("", ""))[0]
        end = info.end or PAIR_TIMES.get(pair, ("", ""))[1]
        real_pair = pair_for_time(start) or pair
        watch = self.db.add_watch(
            tg_id,
            oid,
            lesson_date.isoformat(),
            start,
            end,
            real_pair,
            info.title or "Секция",
            info.teacher,
            info.place,
        )
        self.booking.schedule_watch(watch)
        open_dt = self._open_dt(lesson_date)
        if open_dt <= now_msk(self.config.tzinfo):
            note = "Запись уже должна быть открыта — бот попробует в ближайшие секунды."
        else:
            note = f"Открытие: {open_dt:%d.%m.%Y %H:%M} МСК."
        await self._safe_edit(
            callback.message,
            "⏰ <b>Автозапись включена</b>\n\n"
            + self._summary(info, day, real_pair)
            + f"\n\n{note}\nБот попробует записать вас автоматически и пришлёт результат.",
            ui.lesson_kb(info, day, real_pair, watch),
        )

    async def cb_watch_remove(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        try:
            oid, day, pair = self._parse_lesson_cb(callback.data)
        except (ValueError, IndexError):
            return
        tg_id = callback.from_user.id
        watch = self.db.get_watch_by_oid(tg_id, oid)
        if watch is not None:
            self.booking.cancel_watch(watch)
            self.db.delete_watch(watch.id)
        try:
            client = self.get_client(tg_id)
            info = await asyncio.to_thread(client.eventinfo, oid)
        except (AuthError, JournalError):
            await self._safe_edit(
                callback.message,
                "🔕 Автозапись отменена.",
                ui.simple_back_kb(),
            )
            return
        await self._safe_edit(
            callback.message,
            "🔕 <b>Автозапись отменена.</b>\n\n" + ui.lesson_text(info, day, pair),
            ui.lesson_kb(info, day, pair, None),
        )

    async def cb_watch_remove_list(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        try:
            oid, day, pair = self._parse_lesson_cb(callback.data)
        except (ValueError, IndexError):
            return
        tg_id = callback.from_user.id
        watch = self.db.get_watch_by_oid(tg_id, oid)
        if watch is not None:
            self.booking.cancel_watch(watch)
            self.db.delete_watch(watch.id)
        await self._edit_watchlist(callback)

    async def cb_spot_retry_remove(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        try:
            retry_id = int(callback.data.split(":", 1)[1])
        except (ValueError, IndexError):
            return
        self.db.delete_spot_retry(callback.from_user.id, retry_id)
        await self._edit_watchlist(callback)

    # --- мои записи и автозаписи --------------------------------------

    async def _my_payload(self, tg_id: int) -> list[tuple]:
        client = self.get_client(tg_id)
        history = await asyncio.to_thread(client.history)
        now = now_msk(self.config.tzinfo)
        future = []
        for item in history:
            try:
                start_dt = lesson_start_datetime(item.date, item.start, self.config.tzinfo)
            except ValueError:
                start_dt = None
            if start_dt is None or start_dt > now:
                future.append(item)
        future.sort(key=lambda item: (item.date, item.start))

        oid_map: dict[tuple[date, str], tuple[str, int]] = {}
        weeks: dict[date, None] = {}
        for item in future:
            weeks[week_start(item.date)] = None
        for monday in weeks:
            try:
                lessons = await asyncio.to_thread(client.schedule, monday)
            except AuthError:
                raise
            except JournalError:
                continue
            for lesson in lessons:
                if lesson.status == "booked":
                    oid_map[(lesson.date, lesson.start)] = (lesson.oid, lesson.pair)

        entries: list[tuple] = []
        for item in future:
            oid, pair = oid_map.get(
                (item.date, item.start), (None, pair_for_time(item.start))
            )
            entries.append((item, oid, pair))
        return entries

    async def cmd_my(self, message: Message, state: FSMContext) -> None:
        if await state.get_state() is not None:
            await self._send_screen(
                message, "Сначала завершите вход или отправьте /cancel."
            )
            return
        user = await self._require_user_message(message)
        if user is None:
            return
        try:
            entries = await self._my_payload(message.from_user.id)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(message, exc)
            return
        await self._send_screen(
            message, ui.my_text(entries), ui.my_kb(entries)
        )

    async def cb_my(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        try:
            entries = await self._my_payload(callback.from_user.id)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return
        await self._safe_edit(
            callback.message,
            ui.my_text(entries),
            ui.my_kb(entries),
        )

    async def _send_watchlist(self, message: Message, tg_id: int) -> None:
        watches = self.db.list_watches(tg_id, "pending")
        retries = self.db.list_spot_retries(tg_id, "pending")
        await self._send_screen(
            message,
            ui.watchlist_text(
                watches,
                retries,
                self.config.tzinfo,
                self.config.booking_lead_days,
                self.config.booking_open_time,
                self.config.spot_retry_hours,
            ),
            keyboard=ui.watchlist_kb(watches, retries),
        )

    async def _edit_watchlist(self, callback: CallbackQuery) -> None:
        watches = self.db.list_watches(callback.from_user.id, "pending")
        retries = self.db.list_spot_retries(callback.from_user.id, "pending")
        await self._safe_edit(
            callback.message,
            ui.watchlist_text(
                watches,
                retries,
                self.config.tzinfo,
                self.config.booking_lead_days,
                self.config.booking_open_time,
                self.config.spot_retry_hours,
            ),
            ui.watchlist_kb(watches, retries),
        )

    async def cmd_watch(self, message: Message, state: FSMContext) -> None:
        if await state.get_state() is not None:
            await self._send_screen(
                message, "Сначала завершите вход или отправьте /cancel."
            )
            return
        user = await self._require_user_message(message)
        if user is None:
            return
        await self._send_watchlist(message, message.from_user.id)

    async def cb_watchlist(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        await self._edit_watchlist(callback)

    # --- план записи ---------------------------------------------------

    MAX_PLAN_SLOTS_PER_DAY = 4
    PLAN_SECTIONS_TTL = 600

    def _plan_target_date(self, weekday: int) -> date:
        today = now_msk(self.config.tzinfo).date()
        target = today + timedelta(days=self.config.booking_lead_days)
        return target + timedelta(days=(weekday - target.weekday()) % 7)

    async def _load_plan_sections(
        self, tg_id: int, weekday: int, pair: int, refresh: bool = False
    ) -> tuple[date, list[LessonInfo]]:
        key = (tg_id, weekday, pair)
        cached = self._plan_sections_cache.get(key)
        now = time.monotonic()
        if (
            not refresh
            and cached is not None
            and now - cached[0] < self.PLAN_SECTIONS_TTL
        ):
            return cached[1], cached[2]

        client = self.get_client(tg_id)
        target_date = self._plan_target_date(weekday)
        today = now_msk(self.config.tzinfo).date()
        current_date = today + timedelta(days=(weekday - today.weekday()) % 7)
        dates = [target_date]
        if current_date != target_date:
            dates.append(current_date)

        last_error: Exception | None = None
        for source_date in dates:
            try:
                lessons = await asyncio.to_thread(
                    client.schedule, week_start(source_date)
                )
            except AuthError:
                raise
            except JournalError as exc:
                last_error = exc
                continue

            pair_lessons = [
                lesson
                for lesson in lessons
                if lesson.date == source_date and lesson.pair == pair
            ]
            if not pair_lessons:
                continue

            sections: list[LessonInfo] = []
            seen: set[tuple[str, str, str]] = set()
            for lesson in pair_lessons:
                try:
                    info = await asyncio.to_thread(client.eventinfo, lesson.oid)
                except AuthError:
                    raise
                except JournalError:
                    continue
                if not info.title:
                    info = replace(info, title=lesson.title)
                marker = (
                    _norm_text(info.title),
                    _norm_text(info.teacher),
                    _norm_text(info.place),
                )
                if marker in seen:
                    continue
                seen.add(marker)
                sections.append(info)

            if sections:
                sections.sort(
                    key=lambda item: (
                        _norm_text(item.title),
                        _norm_text(item.teacher),
                        _norm_text(item.place),
                    )
                )
                self._plan_sections_cache[key] = (
                    time.monotonic(),
                    source_date,
                    sections,
                )
                return source_date, sections

        if last_error is not None:
            raise last_error
        return target_date, []

    async def _send_plan(self, message: Message, tg_id: int) -> None:
        entries = self.db.list_plan_entries(tg_id)
        enabled = self.db.get_plan_enabled(tg_id)
        await self._send_screen(
            message,
            ui.plan_text(entries, enabled, self.config.booking_lead_days),
            keyboard=ui.plan_kb(entries, enabled),
        )

    async def _edit_plan(self, callback: CallbackQuery) -> None:
        entries = self.db.list_plan_entries(callback.from_user.id)
        enabled = self.db.get_plan_enabled(callback.from_user.id)
        await self._safe_edit(
            callback.message,
            ui.plan_text(entries, enabled, self.config.booking_lead_days),
            ui.plan_kb(entries, enabled),
        )

    async def cmd_plan(self, message: Message, state: FSMContext) -> None:
        if await state.get_state() is not None:
            await self._send_screen(
                message, "Сначала завершите вход или отправьте /cancel."
            )
            return
        user = await self._require_user_message(message)
        if user is None:
            return
        await self._send_plan(message, message.from_user.id)

    async def cb_plan(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        await self._edit_plan(callback)

    async def cb_plan_add(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        await self._safe_edit(
            callback.message,
            ui.plan_add_text(),
            ui.plan_day_kb(),
        )

    async def cb_plan_day(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        parts = callback.data.split(":")
        if len(parts) != 3:
            return
        try:
            weekday = int(parts[2])
        except ValueError:
            return
        if not 0 <= weekday <= 6:
            return
        await self._safe_edit(
            callback.message,
            ui.plan_pair_text(weekday),
            ui.plan_pair_kb(weekday),
        )

    async def cb_plan_pair(self, callback: CallbackQuery) -> None:
        if await self._require_user_cb(callback) is None:
            await callback.answer()
            return
        parts = callback.data.split(":")
        if len(parts) != 4:
            await callback.answer()
            return
        try:
            weekday = int(parts[2])
            pair = int(parts[3])
        except ValueError:
            await callback.answer()
            return
        if not (0 <= weekday <= 6 and 1 <= pair <= 7):
            await callback.answer()
            return

        await callback.answer("Загружаю занятия...")
        await self._safe_edit(
            callback.message,
            "⏳ Загружаю список занятий...",
            ui.simple_back_kb(),
        )
        try:
            source_date, sections = await self._load_plan_sections(
                callback.from_user.id, weekday, pair
            )
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return
        if not sections:
            await self._safe_edit(
                callback.message,
                ui.plan_no_sections_text(weekday, pair),
                ui.plan_pair_kb(weekday),
            )
            return
        await self._safe_edit(
            callback.message,
            ui.plan_section_text(weekday, pair, source_date, sections),
            ui.plan_section_kb(weekday, pair, sections),
        )

    async def cb_plan_section(self, callback: CallbackQuery) -> None:
        if await self._require_user_cb(callback) is None:
            await callback.answer()
            return
        parts = callback.data.split(":")
        if len(parts) != 5:
            await callback.answer()
            return
        try:
            weekday = int(parts[2])
            pair = int(parts[3])
            index = int(parts[4])
        except ValueError:
            await callback.answer()
            return
        if not (0 <= weekday <= 6 and 1 <= pair <= 7 and index >= 0):
            await callback.answer()
            return

        tg_id = callback.from_user.id
        cached = self._plan_sections_cache.get((tg_id, weekday, pair))
        if (
            cached is None
            or time.monotonic() - cached[0] >= self.PLAN_SECTIONS_TTL
        ):
            await callback.answer(
                "Список обновился, выберите занятие ещё раз."
            )
            await self._safe_edit(
                callback.message,
                "⏳ Загружаю список занятий...",
                ui.simple_back_kb(),
            )
            try:
                source_date, sections = await self._load_plan_sections(
                    tg_id, weekday, pair, refresh=True
                )
            except (AuthError, JournalError) as exc:
                await self._journal_fail(callback, exc)
                return
            if not sections:
                await self._safe_edit(
                    callback.message,
                    ui.plan_no_sections_text(weekday, pair),
                    ui.plan_pair_kb(weekday),
                )
            else:
                await self._safe_edit(
                    callback.message,
                    ui.plan_section_text(weekday, pair, source_date, sections),
                    ui.plan_section_kb(weekday, pair, sections),
                )
            return

        source_date, sections = cached[1], cached[2]
        if index >= len(sections):
            await callback.answer(
                "Список устарел. Выберите пару заново.", show_alert=True
            )
            await self._safe_edit(
                callback.message,
                ui.plan_pair_text(weekday),
                ui.plan_pair_kb(weekday),
            )
            return

        info = sections[index]
        existing = self.db.get_plan_entry(tg_id, weekday, pair)
        if existing is not None and (
            _norm_text(existing.title) == _norm_text(info.title)
            and _norm_text(existing.teacher) == _norm_text(info.teacher)
            and _norm_text(existing.place) == _norm_text(info.place)
        ):
            await callback.answer(
                "Этот слот уже есть в плане.", show_alert=True
            )
            return
        if (
            existing is None
            and self.db.count_plan_entries(tg_id, weekday)
            >= self.MAX_PLAN_SLOTS_PER_DAY
        ):
            await callback.answer(
                f"На этот день уже {self.MAX_PLAN_SLOTS_PER_DAY} слота — "
                "больше не нужно.",
                show_alert=True,
            )
            return

        self.db.add_plan_entry(
            tg_id, weekday, pair, info.title, info.teacher, info.place
        )
        self.db.set_plan_enabled(tg_id, True)
        self.booking.schedule_plan_catch_up(tg_id)
        await callback.answer(
            "Слот обновлён" if existing is not None else "Слот добавлен"
        )
        await self._edit_plan(callback)

    async def cb_plan_delete(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        entries = self.db.list_plan_entries(callback.from_user.id)
        await self._safe_edit(
            callback.message,
            ui.plan_delete_text(entries),
            ui.plan_delete_kb(entries),
        )

    async def cb_plan_remove(self, callback: CallbackQuery) -> None:
        if await self._require_user_cb(callback) is None:
            await callback.answer()
            return
        parts = callback.data.split(":")
        if len(parts) != 3:
            await callback.answer()
            return
        try:
            entry_id = int(parts[2])
        except ValueError:
            await callback.answer()
            return
        self.db.delete_plan_entry(callback.from_user.id, entry_id)
        await callback.answer("Слот удалён")
        await self._edit_plan(callback)

    async def cb_plan_toggle(self, callback: CallbackQuery) -> None:
        if await self._require_user_cb(callback) is None:
            await callback.answer()
            return
        tg_id = callback.from_user.id
        entries = self.db.list_plan_entries(tg_id)
        if not entries:
            await callback.answer(
                "Сначала добавьте хотя бы один слот.", show_alert=True
            )
            return
        enabled = self.db.get_plan_enabled(tg_id)
        self.db.set_plan_enabled(tg_id, not enabled)
        if not enabled:
            self.booking.schedule_plan_catch_up(tg_id)
        await callback.answer("План включён" if not enabled else "План выключен")
        await self._edit_plan(callback)

    async def cb_credit_off(self, callback: CallbackQuery) -> None:
        if await self._require_user_cb(callback) is None:
            await callback.answer()
            return
        self.db.set_plan_enabled(callback.from_user.id, False)
        await callback.answer("Автозапись отключена")
        if callback.message is not None:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except TelegramAPIError:
                pass
            await callback.message.answer(
                ui.credit_off_done_text(), reply_markup=ui.simple_back_kb()
            )

    async def cb_credit_keep(self, callback: CallbackQuery) -> None:
        if await self._require_user_cb(callback) is None:
            await callback.answer()
            return
        await callback.answer("Оставлено")
        if callback.message is not None:
            try:
                await callback.message.edit_reply_markup(reply_markup=None)
            except TelegramAPIError:
                pass
            await callback.message.answer(
                ui.credit_keep_text(), reply_markup=ui.simple_back_kb()
            )

    # --- меню, выход ---------------------------------------------------

    async def cb_home(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        monday = self._current_monday()
        try:
            client = self.get_client(callback.from_user.id)
            lessons = await asyncio.to_thread(client.schedule, monday)
        except (AuthError, JournalError) as exc:
            await self._journal_fail(callback, exc)
            return
        await self._safe_edit(
            callback.message,
            ui.week_text(monday, lessons),
            ui.week_kb(monday, lessons, monday),
        )

    async def cmd_logout(self, message: Message, state: FSMContext) -> None:
        user = self.db.get_user(message.from_user.id)
        if user is None:
            await self._send_screen(
                message, "Аккаунт не найден. Отправьте /start, чтобы войти."
            )
            return
        await self._send_screen(
            message,
            "Удалить сохранённые логин и пароль, а также все автозаписи?",
            keyboard=ui.logout_confirm_kb(),
        )

    async def cb_logout(self, callback: CallbackQuery) -> None:
        await callback.answer()
        if await self._require_user_cb(callback) is None:
            return
        await self._safe_edit(
            callback.message,
            "Удалить сохранённые логин и пароль, а также все автозаписи?",
            ui.logout_confirm_kb(),
        )

    async def cb_logout_yes(self, callback: CallbackQuery, state: FSMContext) -> None:
        await callback.answer()
        tg_id = callback.from_user.id
        for watch in self.db.list_watches(tg_id):
            self.booking.cancel_watch(watch)
        self.db.delete_user(tg_id)
        self.drop_client(tg_id)
        await state.clear()
        await self._safe_edit(
            callback.message,
            "✅ Аккаунт удалён из бота.\n\nЛогин, пароль и автозаписи удалены.",
        )
        await self._send_screen(
            callback.message,
            "Чтобы войти снова, отправьте /start.",
            ReplyKeyboardRemove(),
        )

    async def cb_noop(self, callback: CallbackQuery) -> None:
        await callback.answer()

    # --- меню-текст и fallback ----------------------------------------

    async def on_menu_my(self, message: Message, state: FSMContext) -> None:
        await self.cmd_my(message, state)

    async def on_menu_plan(self, message: Message, state: FSMContext) -> None:
        await self.cmd_plan(message, state)

    async def on_menu_watch(self, message: Message, state: FSMContext) -> None:
        await self.cmd_watch(message, state)

    async def on_menu_help(self, message: Message) -> None:
        await self.cmd_help(message)

    async def on_unknown(self, message: Message) -> None:
        if self.db.get_user(message.from_user.id) is not None:
            await self._send_screen(
                message,
                "Не понял команду. Используйте меню или /help.",
                keyboard=ui.main_menu_kb(),
            )
        else:
            await self._send_screen(
                message, "Отправьте /start, чтобы войти в аккаунт."
            )

