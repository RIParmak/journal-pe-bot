"""Ручная проверка входа и чтения данных journal.unn.ru (без записи)."""

from __future__ import annotations

import getpass
import os

from app.config import load_config
from app.journal import AuthError, JournalClient, JournalError
from app.timeutils import now_msk, week_start


def main() -> int:
    login = os.getenv("JLOGIN") or input("Логин: ").strip()
    password = os.getenv("JPASS") or getpass.getpass("Пароль: ")
    config = load_config()
    client = JournalClient(
        login, password, base_url=config.base_url, timeout=config.request_timeout
    )
    try:
        print("Вход...")
        client.login()
        print("Вход выполнен.")
        monday = week_start(now_msk(config.tzinfo).date())
        lessons = client.schedule(monday)
        print(f"Неделя {monday:%d.%m.%Y}: занятий {len(lessons)}")
        for lesson in lessons[:8]:
            print(
                f"  {lesson.date:%d.%m} {lesson.start}-{lesson.end} "
                f"пара {lesson.pair} [{lesson.status}] oid={lesson.oid} {lesson.title}"
            )
        booked = [lesson for lesson in lessons if lesson.status == "booked"]
        print(f"Записей на неделе: {len(booked)}")
        if booked:
            info = client.eventinfo(booked[0].oid)
            print(
                f"Карточка: {info.title} | {info.date} {info.start}-{info.end} | "
                f"{info.teacher} | {info.place} | "
                f"book={info.can_book} cancel={info.can_cancel} msg={info.message!r}"
            )
        history = client.history()
        print(f"История: {len(history)} записей")
        for item in history[-3:]:
            print(f"  {item.date:%d.%m.%Y} {item.start}-{item.end} {item.title}")
        return 0
    except AuthError as exc:
        print(f"Ошибка входа: {exc}")
        return 1
    except JournalError as exc:
        print(f"Ошибка журнала: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
