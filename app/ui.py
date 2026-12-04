"""Тексты и клавиатуры Telegram-бота."""

from __future__ import annotations

import html
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from aiogram.types import InlineKeyboardMarkup, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder, ReplyKeyboardBuilder

from .db import PlanEntry, SpotRetry, Watch
from .journal import (
    PAIR_TIMES,
    HistoryItem,
    HistorySummary,
    Lesson,
    LessonInfo,
    pair_for_time,
)
from .timeutils import lesson_open_datetime, lesson_start_datetime, now_msk

MENU_SCHEDULE = "📅 Расписание"
MENU_TOMORROW = "📅 На завтра"
MENU_MY = "📌 Мои записи"
MENU_PLAN = "🗓 План записи"
MENU_WATCH = "⏰ Автозапись"
MENU_HELP = "ℹ️ Помощь"

WEEKDAYS = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
WEEKDAYS_FULL = [
    "Понедельник", "Вторник", "Среда", "Четверг", "Пятница", "Суббота", "Воскресенье",
]


def esc(value: object) -> str:
    return html.escape(str(value or ""), quote=False)


def clip(value: str, limit: int = 60) -> str:
    value = " ".join(str(value or "").split())
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def short_name(fio: str) -> str:
    parts = (fio or "").split()
    if len(parts) >= 3:
        return f"{parts[0]} {parts[1][0]}.{parts[2][0]}."
    if len(parts) == 2:
        return f"{parts[0]} {parts[1][0]}."
    return fio or ""


def status_icon(status: str) -> str:
    return {
        "booked": "✅",
        "available": "🟢",
        "unavailable": "⛔",
        "unknown": "⚪",
    }.get(status, "⚪")


def info_icon(info: LessonInfo | None) -> str:
    if info is None:
        return "⚪"
    if info.can_cancel:
        return "✅"
    if info.can_book:
        return "🟢"
    if info.message:
        return "⛔"
    return "⏳"


def is_past(info: LessonInfo, day: date) -> bool:
    lesson_date = info.date or day
    if not info.start:
        return False
    try:
        start_dt = lesson_start_datetime(
            lesson_date, info.start, ZoneInfo("Europe/Moscow")
        )
    except (ValueError, TypeError):
        return False
    return start_dt <= now_msk()


def main_menu_text(login: str, dry_run: bool) -> str:
    lines = [
        "<b>Главное меню</b>",
        f"Вы вошли как <code>{esc(login)}</code>.",
    ]
    if dry_run:
        lines += [
            "",
            "⚠️ <b>DRY_RUN=1</b> — реальная запись отключена. "
            "Бот показывает расписание и имитирует действия.",
        ]
    lines += ["", "Выберите действие на клавиатуре ниже."]
    return "\n".join(lines)


def help_text() -> str:
    return (
        "<b>ℹ️ Помощь</b>\n\n"
        "<b>Команды</b>\n"
        "/schedule — расписание на текущую неделю\n"
        "/tomorrow — расписание на завтра\n"
        "/my — мои записи\n"
        "/plan — недельный план автозаписи\n"
        "/watch — разовая автозапись на конкретную пару\n"
        "/logout — удалить аккаунт из бота\n"
        "/cancel — прервать ввод\n\n"
        "<b>Как записаться</b>\n"
        "1. Откройте «Расписание» и выберите день.\n"
        "2. Выберите пару, затем нужную секцию.\n"
        "3. Нажмите «Записаться» и подтвердите.\n\n"
        "<b>План записи</b>\n"
        "Откройте «🗓 План записи» и добавьте дни, пары и конкретные занятия. "
        "Бот каждый день в 00:00 МСК проверяет занятия, запись на которые "
        "открывается, и записывает до 2 секций в день по плану. Порядок "
        "слотов — приоритет. Бот записывает именно выбранную секцию; если "
        "она недоступна, присылает уведомление и раз в 2 часа проверяет, "
        "не освободилось ли место. Если пары из плана нет, бот "
        "предупредит при открытии записи и ещё раз за день до пары. После "
        "конца семестра план перестаёт записывать.\n\n"
        "<b>Ежедневная сводка</b>\n"
        "Каждый день вечером бот присылает только те пары на завтра, на "
        "которые вы записаны, с преподавателем и местом, а также сколько "
        "занятий посещено, пропущено и осталось и результаты за последние "
        "7 дней. После 29 посещённых занятий бот предложит отключить "
        "автозапись.\n\n"
        "<b>Разовая автозапись</b>\n"
        "Если запись ещё не открыта, в карточке секции появится кнопка "
        "«Автозапись при открытии». Бот попробует записать вас в 00:00 МСК "
        "за 15 дней до занятия и пришлёт результат.\n\n"
        "<b>Лимит</b>\n"
        "Сайт разрешает не более 2 секций в день. Бот не отменяет ваши "
        "записи автоматически: при лимите он пришлёт уведомление.\n\n"
        "<b>Безопасность</b>\n"
        "Пароль хранится в зашифрованном виде. Сообщение с паролем бот "
        "удаляет сразу после прочтения."
    )


def main_menu_kb() -> ReplyKeyboardMarkup:
    builder = ReplyKeyboardBuilder()
    builder.button(text=MENU_SCHEDULE)
    builder.button(text=MENU_TOMORROW)
    builder.button(text=MENU_PLAN)
    builder.button(text=MENU_MY)
    builder.button(text=MENU_WATCH)
    builder.button(text=MENU_HELP)
    builder.adjust(2, 2, 2)
    return builder.as_markup(
        resize_keyboard=True,
        input_field_placeholder="Выберите действие",
    )


def week_text(monday: date, lessons: list[Lesson]) -> str:
    end = monday + timedelta(days=6)
    lines = [
        "<b>📅 Расписание секций</b>",
        f"Неделя <b>{monday:%d.%m} – {end:%d.%m.%Y}</b>",
        "",
    ]
    if lessons:
        lines.append("Выберите день. ✅ — есть запись, 🟢 — есть доступные секции.")
    else:
        lines.append("На эту неделю занятий нет.")
    return "\n".join(lines)


def week_kb(
    monday: date,
    lessons: list[Lesson],
    current_monday: date,
) -> InlineKeyboardMarkup:
    by_day: dict[date, list[Lesson]] = {
        monday + timedelta(days=index): [] for index in range(7)
    }
    for lesson in lessons:
        by_day.setdefault(lesson.date, []).append(lesson)

    builder = InlineKeyboardBuilder()
    for index in range(7):
        day = monday + timedelta(days=index)
        day_lessons = by_day.get(day, [])
        booked = sum(1 for item in day_lessons if item.status == "booked")
        available = sum(1 for item in day_lessons if item.status == "available")
        label = f"{WEEKDAYS[index]} {day:%d.%m}"
        if not day_lessons:
            label += " · —"
        else:
            if booked:
                label += f" · ✅{booked}"
            if available:
                label += f" 🟢{available}"
            if not booked and not available:
                label += f" · {len(day_lessons)}"
        builder.button(text=label, callback_data=f"d:{day.isoformat()}")
    builder.adjust(2, 2, 2, 1)

    builder.button(text="◀ Неделя", callback_data=f"w:{(monday - timedelta(days=7)).isoformat()}")
    builder.button(text="🏠 Текущая", callback_data=f"w:{current_monday.isoformat()}")
    builder.button(text="Неделя ▶", callback_data=f"w:{(monday + timedelta(days=7)).isoformat()}")
    builder.button(text="📌 Мои записи", callback_data="m")
    builder.adjust(2, 2, 2, 1, 3, 1)
    return builder.as_markup()


def day_text(day: date, lessons: list[Lesson]) -> str:
    booked = sum(1 for item in lessons if item.status == "booked")
    lines = [
        f"<b>📅 {WEEKDAYS_FULL[day.weekday()]}, {day:%d.%m.%Y}</b>",
        f"Записей в этот день: <b>{booked} / 2</b>",
        "",
    ]
    if not lessons:
        lines.append("В этот день занятий нет.")
    elif booked >= 2:
        lines.append(
            "⚠️ На этот день уже 2 записи. Сайт не разрешит третью — "
            "отмените одну запись в «Мои записи»."
        )
    else:
        lines.append("Выберите время (пару):")
    return "\n".join(lines)


def day_kb(day: date, lessons: list[Lesson]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    by_pair: dict[int, list[Lesson]] = {}
    for lesson in lessons:
        by_pair.setdefault(lesson.pair, []).append(lesson)

    for pair in sorted(by_pair):
        pair_lessons = by_pair[pair]
        start = PAIR_TIMES.get(pair, ("", ""))[0]
        booked = sum(1 for item in pair_lessons if item.status == "booked")
        available = sum(1 for item in pair_lessons if item.status == "available")
        label = f"{pair} пара · {start} — {len(pair_lessons)} секц."
        if booked:
            label += f" · ✅{booked}"
        if available:
            label += f" 🟢{available}"
        builder.button(text=label, callback_data=f"s:{day.isoformat()}:{pair}")
    builder.adjust(1)

    builder.button(text="◀ К неделе", callback_data=f"w:{(day - timedelta(days=day.weekday())).isoformat()}")
    builder.button(text="🔄 Обновить", callback_data=f"d:{day.isoformat()}")
    builder.button(text="📌 Мои записи", callback_data="m")
    builder.adjust(1)
    return builder.as_markup()


def slot_text(day: date, pair: int, lessons: list[Lesson], infos: list[LessonInfo | None]) -> str:
    start, end = PAIR_TIMES.get(pair, ("", ""))
    lines = [
        f"<b>🕒 {pair} пара · {start}–{end}</b>",
        f"{WEEKDAYS_FULL[day.weekday()]}, {day:%d.%m.%Y} · секций: {len(lessons)}",
        "",
    ]
    for index, (lesson, info) in enumerate(zip(lessons, infos), start=1):
        if info is None:
            lines.append(f"{index}) ⚪ {esc(lesson.title)} — не удалось загрузить")
            continue
        lines.append(f"{index}) {info_icon(info)} <b>{esc(info.title)}</b>")
        details: list[str] = []
        if info.teacher:
            details.append(esc(short_name(info.teacher)))
        if info.place:
            details.append(esc(info.place))
        if details:
            lines.append("   " + " · ".join(details))
        if info.message:
            lines.append(f"   ⛔ {esc(info.message)}")
    return "\n".join(lines)


def slot_kb(day: date, pair: int, lessons: list[Lesson], infos: list[LessonInfo | None]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for index, (lesson, info) in enumerate(zip(lessons, infos), start=1):
        icon = info_icon(info)
        teacher = short_name(info.teacher) if info and info.teacher else ""
        label = f"{index}) {icon}" + (f" {teacher}" if teacher else "")
        builder.button(
            text=label[:60],
            callback_data=f"l:{lesson.oid}:{day.isoformat()}:{pair}",
        )
    builder.adjust(1)
    builder.button(text="◀ К дню", callback_data=f"d:{day.isoformat()}")
    builder.button(text="🔄 Обновить", callback_data=f"s:{day.isoformat()}:{pair}")
    builder.adjust(1)
    return builder.as_markup()


def lesson_text(
    info: LessonInfo,
    day: date,
    pair: int,
    watch: Watch | None = None,
    open_dt: datetime | None = None,
) -> str:
    lesson_date = info.date or day
    start = info.start or PAIR_TIMES.get(pair, ("", ""))[0]
    end = info.end or PAIR_TIMES.get(pair, ("", ""))[1]
    lines = [
        f"<b>🏋️ {esc(info.title or 'Занятие')}</b>",
        f"📅 {lesson_date:%d.%m.%Y} · {start}–{end} · {pair} пара",
    ]
    if info.teacher:
        lines.append(f"👤 {esc(info.teacher)}")
    if info.place:
        lines.append(f"📍 {esc(info.place)}")
    current = info.stats.get("Обучающихся в этот день в этой секции")
    limit = info.stats.get("Максимальная нагрузка преподавателя")
    if current and limit:
        lines.append(f"👥 {esc(current)} / {esc(limit)}")
    lines.append("")

    if is_past(info, day):
        lines.append("⌛ <b>Занятие уже прошло.</b>")
    elif info.can_cancel:
        lines.append("✅ <b>Вы записаны</b> на эту секцию.")
    elif info.can_book:
        lines.append("🟢 <b>Запись открыта</b> — можно записаться.")
    elif info.message:
        lines.append(f"⛔ <b>{esc(info.message)}</b>")
        if "две секции" in info.message.lower():
            lines.append(
                "Бот не будет записывать третью секцию. "
                "Отмените одну запись в «Мои записи»."
            )
    else:
        lines.append(
            "⏳ <b>Запись ещё не открыта.</b> "
            "Можно включить автозапись — бот попробует в момент открытия."
        )

    if watch is not None and watch.status == "pending" and open_dt is not None:
        lines.append(f"⏰ Автозапись включена: {open_dt:%d.%m.%Y %H:%M} МСК.")
    return "\n".join(lines)


def lesson_kb(
    info: LessonInfo,
    day: date,
    pair: int,
    watch: Watch | None,
) -> InlineKeyboardMarkup:
    oid = info.oid
    lesson_date = (info.date or day).isoformat()
    builder = InlineKeyboardBuilder()

    if info.can_book:
        builder.button(text="✅ Записаться", callback_data=f"b:{oid}:{lesson_date}:{pair}")
    elif info.can_cancel:
        builder.button(text="❌ Отменить запись", callback_data=f"c:{oid}:{lesson_date}:{pair}")
    elif not info.message and not is_past(info, day):
        if watch is not None and watch.status == "pending":
            builder.button(text="🔕 Убрать автозапись", callback_data=f"x:{oid}:{lesson_date}:{pair}")
        else:
            builder.button(text="⏰ Автозапись при открытии", callback_data=f"a:{oid}:{lesson_date}:{pair}")

    if info.can_book and watch is not None and watch.status == "pending":
        builder.button(text="🔕 Убрать автозапись", callback_data=f"x:{oid}:{lesson_date}:{pair}")
    if info.message and "две секции" in info.message.lower():
        builder.button(text="📌 Мои записи", callback_data="m")

    builder.button(text="🔄 Обновить", callback_data=f"l:{oid}:{lesson_date}:{pair}")
    builder.button(text="◀ Назад", callback_data=f"s:{lesson_date}:{pair}")
    builder.adjust(1)
    return builder.as_markup()


def book_confirm_text(info: LessonInfo, day: date, pair: int) -> str:
    lesson_date = info.date or day
    start = info.start or PAIR_TIMES.get(pair, ("", ""))[0]
    end = info.end or PAIR_TIMES.get(pair, ("", ""))[1]
    lines = [
        "<b>Подтвердите запись</b>",
        "",
        f"🏋️ {esc(info.title)}",
        f"📅 {lesson_date:%d.%m.%Y} · {start}–{end}",
    ]
    if info.teacher:
        lines.append(f"👤 {esc(info.teacher)}")
    if info.place:
        lines.append(f"📍 {esc(info.place)}")
    lines += ["", "Записать вас на эту секцию?"]
    return "\n".join(lines)


def book_confirm_kb(oid: str, day: date, pair: int) -> InlineKeyboardMarkup:
    lesson_date = day.isoformat()
    builder = InlineKeyboardBuilder()
    builder.button(text="✅ Подтвердить запись", callback_data=f"B:{oid}:{lesson_date}:{pair}")
    builder.button(text="◀ Отмена", callback_data=f"l:{oid}:{lesson_date}:{pair}")
    builder.adjust(1)
    return builder.as_markup()


def cancel_confirm_text(info: LessonInfo, day: date, pair: int) -> str:
    lesson_date = info.date or day
    start = info.start or PAIR_TIMES.get(pair, ("", ""))[0]
    end = info.end or PAIR_TIMES.get(pair, ("", ""))[1]
    return (
        "<b>Отменить запись?</b>\n\n"
        f"🏋️ {esc(info.title)}\n"
        f"📅 {lesson_date:%d.%m.%Y} · {start}–{end}\n\n"
        "Сайт удалит вашу запись на эту секцию."
    )


def cancel_confirm_kb(oid: str, day: date, pair: int) -> InlineKeyboardMarkup:
    lesson_date = day.isoformat()
    builder = InlineKeyboardBuilder()
    builder.button(text="❌ Да, отменить", callback_data=f"C:{oid}:{lesson_date}:{pair}")
    builder.button(text="◀ Нет, оставить", callback_data=f"l:{oid}:{lesson_date}:{pair}")
    builder.adjust(1)
    return builder.as_markup()


def my_text(entries: list[tuple[HistoryItem, str | None, int]]) -> str:
    lines = ["<b>📌 Мои записи</b>", f"Всего: <b>{len(entries)}</b>", ""]
    if not entries:
        lines.append("Будущих записей нет.")
        return "\n".join(lines)
    for item, _oid, _pair in entries:
        lines.append(
            f"• <b>{item.date:%d.%m}, {WEEKDAYS[item.date.weekday()].lower()} · "
            f"{item.start}–{item.end}</b>"
        )
        lines.append(f"  {esc(item.title)}")
        details: list[str] = []
        if item.teacher:
            details.append(esc(short_name(item.teacher)))
        if item.place:
            details.append(esc(item.place))
        if details:
            lines.append("  " + " · ".join(details))
    return "\n".join(lines)


def my_kb(entries: list[tuple[HistoryItem, str | None, int]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for item, oid, pair in entries:
        if not oid:
            continue
        builder.button(
            text=f"❌ {item.date:%d.%m} {item.start}",
            callback_data=f"c:{oid}:{item.date.isoformat()}:{pair}",
        )
    builder.adjust(2)
    builder.button(text="🏠 Текущая неделя", callback_data="h")
    builder.adjust(2)
    return builder.as_markup()


def watchlist_text(
    watches: list[Watch],
    retries: list[SpotRetry],
    tz: ZoneInfo,
    lead_days: int,
    open_time,
    retry_hours: int = 2,
) -> str:
    lines = ["<b>⏰ Автозаписи</b>", ""]
    if not watches and not retries:
        lines.append("Активных автозаписей нет.")
        return "\n".join(lines)
    for watch in watches:
        lesson_date = date.fromisoformat(watch.lesson_date)
        open_dt = lesson_open_datetime(lesson_date, lead_days, open_time, tz)
        lines.append(
            f"• <b>{lesson_date:%d.%m.%Y} · {watch.start_time}–{watch.end_time}</b> — "
            f"{esc(watch.title)}"
        )
        details: list[str] = []
        if watch.teacher:
            details.append(esc(short_name(watch.teacher)))
        if watch.place:
            details.append(esc(watch.place))
        if details:
            lines.append("  " + " · ".join(details))
        lines.append(f"  Открытие: {open_dt:%d.%m.%Y %H:%M} МСК")

    if retries:
        if watches:
            lines.append("")
        lines.append("<b>⏳ Слежу за местами</b>")
        lines.append(
            f"Проверка раз в {retry_hours} ч, пока не появится место."
        )
        for retry in retries:
            lesson_date = date.fromisoformat(retry.lesson_date)
            lines.append(
                f"• <b>{lesson_date:%d.%m.%Y} · "
                f"{retry.start_time}–{retry.end_time}</b> — {esc(retry.title)}"
            )
            details = []
            if retry.teacher:
                details.append(esc(short_name(retry.teacher)))
            if retry.place:
                details.append(esc(retry.place))
            if details:
                lines.append("  " + " · ".join(details))
            lines.append(f"  Попыток: {retry.attempts}")
    return "\n".join(lines)


def watchlist_kb(
    watches: list[Watch], retries: list[SpotRetry]
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for watch in watches:
        builder.button(
            text=f"🔕 {date.fromisoformat(watch.lesson_date):%d.%m} {watch.start_time}",
            callback_data=f"X:{watch.oid}:{watch.lesson_date}:{watch.pair}",
        )
    for retry in retries:
        builder.button(
            text=f"🔕 {date.fromisoformat(retry.lesson_date):%d.%m} {retry.start_time}",
            callback_data=f"R:{retry.id}",
        )
    builder.adjust(2)
    builder.button(text="🏠 Текущая неделя", callback_data="h")
    builder.adjust(2)
    return builder.as_markup()


def plan_text(entries: list[PlanEntry], enabled: bool, lead_days: int = 15) -> str:
    lines = ["<b>🗓 План записи</b>", ""]
    if not entries:
        lines += [
            "План пуст.",
            "",
            "Добавьте дни, пары и конкретные занятия, на которые бот должен "
            "записывать вас автоматически. Например: Пн — 3 пара — Секция ОФП.",
            "",
            "Бот проверяет занятия, запись на которые открывается "
            f"за {lead_days} дней, и записывает до 2 секций в день.",
        ]
        return "\n".join(lines)

    lines.append("✅ <b>План включён.</b>" if enabled else "⏸ <b>План выключен.</b>")
    lines.append(
        f"Бот записывает до 2 секций в день, когда открывается запись "
        f"(за {lead_days} дней в 00:00 МСК)."
    )
    lines.append("")
    by_day: dict[int, list[PlanEntry]] = {}
    for entry in entries:
        by_day.setdefault(entry.weekday, []).append(entry)
    short_days = len(by_day) > 1
    for weekday in range(7):
        day_entries = by_day.get(weekday)
        if not day_entries:
            continue
        day_name = WEEKDAYS[weekday] if short_days else WEEKDAYS_FULL[weekday]
        lines.append(f"<b>{day_name}</b>")
        for index, entry in enumerate(day_entries, start=1):
            start, end = PAIR_TIMES.get(entry.pair, ("", ""))
            lines.append(f"  {index}. {entry.pair} пара · {start}–{end}")
            if entry.title:
                details = [esc(entry.title)]
                if entry.teacher:
                    details.append(esc(short_name(entry.teacher)))
                if entry.place:
                    details.append(esc(entry.place))
                lines.append("     " + " · ".join(details))
            else:
                lines.append("     любая доступная секция")
        lines.append("")
    lines.append(
        "Порядок слотов — приоритет. Бот записывает именно выбранное занятие; "
        "если оно недоступно, присылает уведомление и не подставляет другое."
    )
    return "\n".join(lines)


def plan_kb(entries: list[PlanEntry], enabled: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="➕ Добавить слот", callback_data="p:add")
    if entries:
        builder.button(text="🗑 Удалить слот", callback_data="p:del")
        builder.button(
            text="⏸ Выключить план" if enabled else "▶️ Включить план",
            callback_data="p:toggle",
        )
    builder.button(text="🏠 Текущая неделя", callback_data="h")
    builder.adjust(1)
    return builder.as_markup()


def plan_add_text() -> str:
    return (
        "<b>➕ Добавить слот в план</b>\n\n"
        "Выберите день недели, пару и конкретное занятие. Бот будет "
        "записывать вас именно на выбранную секцию."
    )


def plan_day_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for index in range(7):
        builder.button(text=WEEKDAYS[index], callback_data=f"p:day:{index}")
    builder.button(text="◀ Назад", callback_data="p:back")
    builder.adjust(4, 3, 1)
    return builder.as_markup()


def plan_pair_text(weekday: int) -> str:
    return (
        f"<b>{WEEKDAYS_FULL[weekday]}</b>\n\n"
        "Выберите пару. Время пар одинаковое для всех дней.\n\n"
        "После пары бот покажет занятия из расписания — выберете нужное."
    )


def plan_pair_kb(weekday: int) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for pair in range(1, 8):
        start, end = PAIR_TIMES.get(pair, ("", ""))
        builder.button(
            text=f"{pair} пара · {start}–{end}",
            callback_data=f"p:pair:{weekday}:{pair}",
        )
    builder.button(text="◀ Назад", callback_data="p:add")
    builder.adjust(1)
    return builder.as_markup()


def plan_section_text(
    weekday: int,
    pair: int,
    source_date: date,
    sections: list[LessonInfo],
) -> str:
    start, end = PAIR_TIMES.get(pair, ("", ""))
    lines = [
        f"<b>{WEEKDAYS_FULL[weekday]} · {pair} пара</b>",
        f"{start}–{end}",
        "",
        f"Занятия по расписанию на {source_date:%d.%m.%Y}:",
        "",
    ]
    for index, info in enumerate(sections, start=1):
        lines.append(f"<b>{index}. {esc(info.title)}</b>")
        details: list[str] = []
        if info.teacher:
            details.append(esc(short_name(info.teacher)))
        if info.place:
            details.append(esc(info.place))
        if details:
            lines.append("   " + " · ".join(details))
        if info.can_cancel:
            lines.append("   ✅ вы уже записаны")
        elif info.can_book:
            lines.append("   🟢 запись открыта")
        lines.append("")
    lines.append(
        "Нажмите номер занятия, чтобы добавить его в план. "
        "Доступность бот проверит заново в день открытия записи."
    )
    return "\n".join(lines)


def plan_section_kb(
    weekday: int, pair: int, sections: list[LessonInfo]
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for index, info in enumerate(sections):
        label = f"{index + 1}. {info.title}"
        if info.teacher:
            label += f" · {short_name(info.teacher)}"
        builder.button(
            text=clip(label, 60),
            callback_data=f"p:sec:{weekday}:{pair}:{index}",
        )
    builder.button(text="◀ Назад", callback_data=f"p:day:{weekday}")
    builder.adjust(1)
    return builder.as_markup()


def plan_no_sections_text(weekday: int, pair: int) -> str:
    start, end = PAIR_TIMES.get(pair, ("", ""))
    return (
        f"<b>{WEEKDAYS_FULL[weekday]} · {pair} пара</b>\n"
        f"{start}–{end}\n\n"
        "На эту пару в расписании пока нет занятий. "
        "Выберите другую пару или попробуйте позже."
    )


def plan_delete_text(entries: list[PlanEntry]) -> str:
    lines = ["<b>🗑 Удалить слот из плана</b>", ""]
    if not entries:
        lines.append("В плане пока нет слотов.")
    else:
        lines.append("Нажмите на слот, который нужно удалить:")
    return "\n".join(lines)


def plan_delete_kb(entries: list[PlanEntry]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for entry in entries:
        label = f"❌ {WEEKDAYS[entry.weekday]} · {entry.pair} пара"
        if entry.title:
            label += f" · {entry.title}"
        builder.button(
            text=clip(label, 60),
            callback_data=f"p:rm:{entry.id}",
        )
    builder.button(text="◀ Назад", callback_data="p:back")
    builder.adjust(1)
    return builder.as_markup()


def plan_d1_reminder_text(
    target: date, missing: list[tuple[PlanEntry, str]]
) -> str:
    lines = [
        "<b>⚠️ Напоминание по плану записи</b>",
        f"📅 Завтра, {target:%d.%m.%Y} · {WEEKDAYS_FULL[target.weekday()]}",
        "",
        "Не получится выполнить:",
    ]
    for entry, reason in missing:
        start, end = PAIR_TIMES.get(entry.pair, ("", ""))
        label = f"• {entry.pair} пара · {start}–{end}"
        if entry.title:
            label += f" — {esc(entry.title)}"
        lines.append(label)
        lines.append(f"  {esc(reason)}")
    lines += [
        "",
        "Бот не подставляет другую пару или секцию. "
        "Проверьте расписание вручную.",
    ]
    return "\n".join(lines)


def semester_end_text(end: date) -> str:
    return (
        "<b>🏁 Семестр завершён</b>\n\n"
        f"Дата окончания: {end:%d.%m.%Y}.\n"
        "План записи остановлен: бот больше не записывает на пары после "
        "этой даты. Слоты плана сохранены — перед новым семестром обновите "
        "дату окончания в настройках."
    )


def _spot_retry_body(
    retry: SpotRetry, info: LessonInfo | None = None
) -> list[str]:
    lesson_date = date.fromisoformat(retry.lesson_date)
    title = info.title if info is not None and info.title else retry.title
    start = info.start if info is not None and info.start else retry.start_time
    end = info.end if info is not None and info.end else retry.end_time
    teacher = info.teacher if info is not None and info.teacher else retry.teacher
    place = info.place if info is not None and info.place else retry.place
    lines = [
        f"🏋️ <b>{esc(title)}</b>",
        f"📅 {lesson_date:%d.%m.%Y} · {start}–{end}",
    ]
    if teacher:
        lines.append(f"👤 {esc(short_name(teacher))}")
    if place:
        lines.append(f"📍 {esc(place)}")
    return lines


def spot_retry_success_text(
    retry: SpotRetry, info: LessonInfo | None, dry_run: bool = False
) -> str:
    lines = [
        "🧪 <b>Тестовый режим: место появилось</b>"
        if dry_run
        else "✅ <b>Место освободилось — вы записаны!</b>",
        "",
    ]
    lines += _spot_retry_body(retry, info)
    if not dry_run:
        lines += ["", "Бот проверял места автоматически и записал вас."]
    return "\n".join(lines)


def spot_retry_already_text(retry: SpotRetry) -> str:
    return "\n".join(
        ["ℹ️ <b>Вы уже записаны</b>", ""] + _spot_retry_body(retry)
    )


def spot_retry_limit_text(retry: SpotRetry) -> str:
    lines = ["⚠️ <b>Место появилось, но записаться нельзя</b>", ""]
    lines += _spot_retry_body(retry)
    lines += [
        "",
        "На этот день уже 2 записи — сайт не разрешает третью. "
        "Бот не стал отменять существующие записи.",
    ]
    return "\n".join(lines)


def spot_retry_unknown_text(retry: SpotRetry) -> str:
    lines = ["⚠️ <b>Запись отправлена, но не подтверждена</b>", ""]
    lines += _spot_retry_body(retry)
    lines += [
        "",
        "Сайт ответил «Успешно добавлено», но проверка не показала запись. "
        "Откройте «Мои записи» и проверьте вручную.",
    ]
    return "\n".join(lines)


def spot_retry_expired_text(retry: SpotRetry, reason: str) -> str:
    lines = ["⌛ <b>Наблюдение за местом остановлено</b>", ""]
    lines += _spot_retry_body(retry)
    if reason:
        lines += ["", f"Причина: {esc(reason)}"]
    return "\n".join(lines)


def _mark_icon(mark: str) -> str:
    value = (mark or "").strip().upper()
    if value == "V":
        return "✅"
    if value == "Н":
        return "❌"
    return "⏳"


def daily_digest_text(
    today: date,
    tomorrow: date,
    summary: HistorySummary,
    history: list[HistoryItem],
    tomorrow_booked: list[LessonInfo] | None,
    has_lessons: bool = False,
    semester_end: date | None = None,
) -> str:
    lines = ["📊 Физкультура: сводка", f"📅 {today:%d.%m.%Y}", ""]

    lines.append(f"Завтра, {tomorrow:%d.%m.%Y}")
    if tomorrow_booked is None:
        lines.append("Расписание на завтра пока недоступно.")
    elif not tomorrow_booked:
        if not has_lessons and semester_end is not None and tomorrow > semester_end:
            lines.append("🏁 Семестр завершён — пар больше нет.")
        elif not has_lessons:
            lines.append("Пар физры нет.")
        else:
            lines.append("На завтра вы не записаны.")
    else:
        lines.append("━━━━━━━━━━━━━━")
        lines.append("✅ Вы записаны на завтра")
        lines.append("━━━━━━━━━━━━━━")
        for info in sorted(
            tomorrow_booked, key=lambda item: (item.start, item.title)
        ):
            pair = pair_for_time(info.start)
            start = info.start or PAIR_TIMES.get(pair, ("", ""))[0]
            end = info.end or PAIR_TIMES.get(pair, ("", ""))[1]
            prefix = f"{pair} пара · " if pair else ""
            lines.append(f"• {prefix}{start}–{end} — {esc(info.title)}")
            details: list[str] = []
            if info.teacher:
                details.append(f"👤 {esc(short_name(info.teacher))}")
            if info.place:
                details.append(f"📍 {esc(info.place)}")
            if details:
                lines.append("  " + " · ".join(details))
        lines.append("━━━━━━━━━━━━━━")

    upcoming = sorted(
        [
            item
            for item in history
            if not (item.mark or "").strip() and item.date >= today
        ],
        key=lambda item: (item.date, item.start),
    )
    lines.append("")
    lines.append("Учебный план")
    if summary.plan_total:
        lines.append(
            f"Всего по плану: {summary.plan_total} · "
            f"посещено: {summary.attended} · "
            f"пропущено: {summary.missed} · "
            f"осталось: {summary.remaining}"
        )
        if summary.fizkultura_attended:
            lines.append(
                f"Секция: {summary.section_attended} · "
                f"физкультура: {summary.fizkultura_attended}"
            )
    else:
        lines.append("Итоги семестра на сайте пока недоступны.")
    lines.append(f"📌 Записан на будущие: {len(upcoming)} пар")

    if upcoming:
        lines.append("")
        lines.append("Ближайшие записи")
        for item in upcoming[:6]:
            lines.append(
                f"• {item.date:%d.%m} {item.start} — {esc(item.title)}"
            )
            details: list[str] = []
            if item.teacher:
                details.append(f"👤 {esc(short_name(item.teacher))}")
            if item.place:
                details.append(f"📍 {esc(item.place)}")
            if details:
                lines.append("  " + " · ".join(details))
        if len(upcoming) > 6:
            lines.append(f"… и ещё {len(upcoming) - 6}")

    week_ago = today - timedelta(days=7)
    results = sorted(
        [
            item
            for item in history
            if week_ago <= item.date < today
            and (item.mark or "").strip().upper() in {"V", "Н"}
        ],
        key=lambda item: (item.date, item.start),
        reverse=True,
    )
    if results:
        attended_week = sum(
            1 for item in results if (item.mark or "").strip().upper() == "V"
        )
        missed_week = len(results) - attended_week
        lines.append("")
        lines.append(
            f"Результаты за 7 дней: ✅ {attended_week} · ❌ {missed_week}"
        )
        for item in results[:8]:
            lines.append(
                f"{_mark_icon(item.mark)} {item.date:%d.%m} {item.start} — "
                f"{esc(item.title)}"
            )

    if semester_end is not None and today > semester_end:
        lines.append("")
        lines.append("🏁 Семестр завершён, план больше не записывает.")
    return "\n".join(lines)


def credit_offer_text(attended: int, threshold: int) -> str:
    return (
        "━━━━━━━━━━━━━━\n"
        f"🎓 Вы посетили {attended} занятий (порог: {threshold}).\n"
        "Автозапись больше не обязательна — её можно отключить, чтобы бот "
        "не занимал места на будущие пары.\n"
        "Уже созданные записи останутся в силе."
    )


def credit_offer_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="⏸ Отключить автозапись", callback_data="cr:off")
    builder.button(text="Оставить автозапись", callback_data="cr:keep")
    builder.button(text="🏠 Текущая неделя", callback_data="h")
    builder.button(text="📌 Мои записи", callback_data="m")
    builder.adjust(1)
    return builder.as_markup()


def credit_off_done_text() -> str:
    return (
        "⏸ <b>Автозапись отключена</b>\n\n"
        "Бот больше не будет записывать вас по плану. "
        "Уже созданные записи остались в силе."
    )


def credit_keep_text() -> str:
    return (
        "Ок, автозапись продолжит работать.\n\n"
        "Отключить её можно в любой момент в «🗓 План записи»."
    )


def after_booking_kb(monday: date) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="📌 Мои записи", callback_data="m")
    builder.button(text="📅 Расписание", callback_data=f"w:{monday.isoformat()}")
    builder.adjust(1)
    return builder.as_markup()


def simple_back_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🏠 Текущая неделя", callback_data="h")
    builder.button(text="📌 Мои записи", callback_data="m")
    builder.adjust(1)
    return builder.as_markup()


def logout_confirm_kb() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="🗑 Да, удалить", callback_data="L:yes")
    builder.button(text="◀ Отмена", callback_data="h")
    builder.adjust(1)
    return builder.as_markup()
