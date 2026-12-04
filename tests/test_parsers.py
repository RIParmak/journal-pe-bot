from __future__ import annotations

import tempfile
import unittest
from datetime import date, datetime, time
from pathlib import Path
from zoneinfo import ZoneInfo

from app.db import Database, PlanEntry
from app.journal import (
    HistoryItem,
    HistorySummary,
    Lesson,
    LessonInfo,
    pair_for_time,
    parse_eventinfo_html,
    parse_history_html,
    parse_history_summary_html,
    parse_schedule_html,
    parse_setsection_response,
)
from app.timeutils import lesson_open_datetime, week_start
from app.ui import (
    credit_offer_text,
    daily_digest_text,
    plan_d1_reminder_text,
    plan_day_kb,
    plan_text,
)


SCHEDULE_HTML = """
<div class="timetable-week show-time">
  <div class="timetable-axis"></div>
  <div class="timetable-columns">
    <div class="timetable-column">
      <div class="timetable-column-header">Понедельник<p>14.12</p></div>
      <div class="timetable-column-content">
        <div class="timetable-item">
          <a class="timetable-title" onclick="getpopup(111)"
             style="top: 0px; background-color: #e6f5d7;">Секция ОФП</a>
        </div>
        <div class="timetable-item">
          <a class="timetable-title" onclick="getpopup(222)"
             style="top: 110px; background-color: #B0E0E6;">Секция ОФП</a>
        </div>
      </div>
    </div>
  </div>
</div>
"""


EVENT_MAIN = """
<div class="tab-pane active" id="main">
  <table>
    <tr><td><strong>Название предмета:</strong></td><td>Секция ОФП</td></tr>
    <tr><td><strong>Дата и время:</strong></td><td>15.12.2026 10:50-12:20</td></tr>
    <tr><td><strong>Преподаватель:</strong></td><td>Ерунов Сергей Сергеевич</td></tr>
    <tr><td><strong>Место проведения:</strong></td><td>Общежитие №9, Тренажерный зал</td></tr>
  </table>
</div>
"""

EVENT_BOOK = EVENT_MAIN + """
<div class="tab-pane" id="sect">
  <table>
    <tr><td><strong>Максимальная нагрузка преподавателя:</strong></td><td>30</td></tr>
    <tr><td><strong>Обучающихся в этот день в этой секции:</strong></td><td>22</td></tr>
  </table>
  <button onclick=" this.disabled=true; setsection(333,'s1',0)">Запись на секцию</button>
</div>
"""

EVENT_CANCEL = EVENT_MAIN + """
<div class="tab-pane" id="sect">
  <button onclick=" this.disabled=true; setsection(444,'s1',1)">Отменить запись</button>
</div>
"""

EVENT_LIMIT = EVENT_MAIN + """
<div class="tab-pane" id="sect">
  <div class="col-md-12"><p class="text-center"
    style="color: #f00; font-size: 18px;">Нельзя записаться более чем на две секции в день</p></div>
</div>
"""

EVENT_NOT_OPEN = EVENT_MAIN + """
<div class="tab-pane" id="sect">
  <table>
    <tr><td><strong>Максимальная нагрузка преподавателя:</strong></td><td>30</td></tr>
  </table>
</div>
"""

HISTORY_HTML = """
<div id="legend" class="collapse">
  <div class="card-body">
    <table class="table">
      <thead><tr><th>Дата</th><th>Предмет</th><th>Преподаватель</th><th>Место</th><th>Оценка</th></tr></thead>
      <tbody>
        <tr><td>2026-12-15 10:50 - 12:20</td><td>Секция ОФП</td>
            <td>Сульдин Павел Александрович</td><td>Общежитие №9</td><td></td>
        <tr><td>15.12.2026 13:00 - 14:30</td><td>Секция ОФП</td>
            <td>Морозова Надежда Валерьевна</td><td>Общежитие №9</td><td>V</td>
      </tbody>
    </table>
  </div>
</div>
"""


SUMMARY_HTML = """
<a class="nav-link active">Семестр 3</a>
<div class="card">
  <h5 class="card-title">Занятий по учебному плану</h5>
  <span class="counter">32</span>
</div>
<div class="card">
  <h5 class="card-title">Посетил всего</h5>
  <span class="counter">13 Секция 13 Физкультура 0</span>
</div>
<div class="card">
  <h5 class="card-title">Пропущено</h5>
  <span class="counter">17</span>
</div>
<div class="card">
  <h5 class="card-title">Осталось посетить занятий</h5>
  <span class="counter">19</span>
</div>
"""


class ParserTests(unittest.TestCase):
    def test_schedule(self) -> None:
        lessons = parse_schedule_html(SCHEDULE_HTML, date(2026, 12, 14))
        self.assertEqual(len(lessons), 2)
        first, second = lessons
        self.assertIsInstance(first, Lesson)
        self.assertEqual(first.oid, "111")
        self.assertEqual(first.date, date(2026, 12, 14))
        self.assertEqual(first.pair, 1)
        self.assertEqual(first.start, "07:30")
        self.assertEqual(first.status, "booked")
        self.assertEqual(second.pair, 3)
        self.assertEqual(second.status, "available")

    def test_event_book(self) -> None:
        info = parse_eventinfo_html(EVENT_BOOK, "333")
        self.assertIsInstance(info, LessonInfo)
        self.assertTrue(info.can_book)
        self.assertFalse(info.can_cancel)
        self.assertEqual(info.title, "Секция ОФП")
        self.assertEqual(info.date, date(2026, 12, 15))
        self.assertEqual(info.start, "10:50")
        self.assertEqual(info.end, "12:20")
        self.assertEqual(info.teacher, "Ерунов Сергей Сергеевич")
        self.assertEqual(info.stats["Максимальная нагрузка преподавателя"], "30")

    def test_event_cancel(self) -> None:
        info = parse_eventinfo_html(EVENT_CANCEL, "444")
        self.assertIsNotNone(info)
        self.assertTrue(info.can_cancel)
        self.assertFalse(info.can_book)

    def test_event_limit(self) -> None:
        info = parse_eventinfo_html(EVENT_LIMIT, "555")
        self.assertIsNotNone(info)
        self.assertFalse(info.can_book)
        self.assertFalse(info.can_cancel)
        self.assertIn("две секции", info.message)

    def test_event_not_open(self) -> None:
        info = parse_eventinfo_html(EVENT_NOT_OPEN, "666")
        self.assertIsNotNone(info)
        self.assertFalse(info.can_book)
        self.assertFalse(info.can_cancel)
        self.assertEqual(info.message, "")

    def test_history(self) -> None:
        items = parse_history_html(HISTORY_HTML)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0].date, date(2026, 12, 15))
        self.assertEqual(items[0].start, "10:50")
        self.assertEqual(items[1].date, date(2026, 12, 15))
        self.assertEqual(items[1].mark, "V")

    def test_history_summary(self) -> None:
        summary = parse_history_summary_html(SUMMARY_HTML)
        self.assertEqual(summary.semester, "Семестр 3")
        self.assertEqual(summary.plan_total, 32)
        self.assertEqual(summary.attended, 13)
        self.assertEqual(summary.missed, 17)
        self.assertEqual(summary.remaining, 19)
        self.assertEqual(summary.section_attended, 13)
        self.assertEqual(summary.fizkultura_attended, 0)

    def test_setsection_response(self) -> None:
        added = parse_setsection_response("\n\nУспешно добавлено\n\n")
        self.assertTrue(added.ok)
        self.assertEqual(added.action, "book")
        removed = parse_setsection_response("\n\nУспешно удалено\n\n")
        self.assertTrue(removed.ok)
        self.assertEqual(removed.action, "cancel")
        failed = parse_setsection_response("")
        self.assertFalse(failed.ok)

    def test_time_helpers(self) -> None:
        self.assertEqual(pair_for_time("10:50"), 3)
        self.assertEqual(pair_for_time("00:00"), 0)
        self.assertEqual(week_start(date(2026, 12, 17)), date(2026, 12, 14))
        tz = ZoneInfo("Europe/Moscow")
        open_dt = lesson_open_datetime(date(2026, 12, 15), 15, time(0, 0), tz)
        self.assertEqual(open_dt, datetime(2026, 11, 30, 0, 0, tzinfo=tz))

    def test_daily_digest_only_booked(self) -> None:
        summary = HistorySummary("Семестр 3", 32, 13, 17, 19)
        tomorrow = date(2026, 12, 4)
        history = [
            HistoryItem(
                tomorrow,
                "10:50",
                "12:20",
                "Секция ОФП",
                "Иванов Иван Иванович",
                "Зал 1",
                "",
            )
        ]
        booked = [
            LessonInfo(
                "777",
                "Секция ОФП",
                tomorrow,
                "10:50",
                "12:20",
                "Иванов Иван Иванович",
                "Зал 1",
                can_book=False,
                can_cancel=True,
                message="",
            )
        ]
        text = daily_digest_text(
            date(2026, 12, 3),
            tomorrow,
            summary,
            history,
            booked,
            has_lessons=True,
            semester_end=date(2026, 12, 26),
        )
        self.assertIn("Секция ОФП", text)
        self.assertIn("Иванов И.И.", text)
        self.assertIn("Зал 1", text)
        self.assertNotIn("есть места", text)

        empty = daily_digest_text(
            date(2026, 12, 3),
            tomorrow,
            summary,
            history,
            [],
            has_lessons=True,
            semester_end=date(2026, 12, 26),
        )
        self.assertIn("На завтра вы не записаны", empty)

    def test_credit_offer_text(self) -> None:
        text = credit_offer_text(29, 29)
        self.assertIn("29", text)
        self.assertIn("отключить", text.lower())
        self.assertIn("останутся в силе", text)

    def test_plan_weekdays(self) -> None:
        monday = PlanEntry(1, 1, 0, 3, "Секция ОФП", "", "", 0, "", "")
        tuesday = PlanEntry(2, 1, 1, 3, "Секция ОФП", "", "", 0, "", "")

        many = plan_text([monday, tuesday], True)
        self.assertIn("Пн", many)
        self.assertIn("Вт", many)
        self.assertNotIn("Понедельник", many)

        single = plan_text([monday], True)
        self.assertIn("Понедельник", single)

        labels = [
            button.text
            for row in plan_day_kb().inline_keyboard
            for button in row
        ]
        self.assertIn("Пн", labels)
        self.assertNotIn("Понедельник", labels)

        reminder = plan_d1_reminder_text(
            date(2026, 12, 7), [(monday, "нет мест")]
        )
        self.assertIn("07.12.2026 · Понедельник", reminder)


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.sqlite3")
        self.db.init()

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_user_and_watch(self) -> None:
        self.db.upsert_user(1, "s1", "enc")
        user = self.db.get_user(1)
        self.assertIsNotNone(user)
        self.assertEqual(user.login, "s1")

        watch = self.db.add_watch(
            1, "111", "2026-12-15", "10:50", "12:20", 3, "Секция ОФП", "Преподаватель", "Зал"
        )
        self.assertEqual(watch.status, "pending")
        self.assertEqual(len(self.db.list_watches(1, "pending")), 1)
        self.assertEqual(len(self.db.list_pending_watches()), 1)

        self.db.update_watch_status(watch.id, "booked")
        self.assertEqual(self.db.get_watch(watch.id).status, "booked")
        self.assertEqual(len(self.db.list_pending_watches()), 0)

        self.db.delete_watch(watch.id)
        self.assertIsNone(self.db.get_watch(watch.id))

        self.db.upsert_user(1, "s2", "enc2")
        self.assertEqual(self.db.get_user(1).login, "s2")

        self.db.delete_user(1)
        self.assertIsNone(self.db.get_user(1))

    def test_plan(self) -> None:
        self.db.upsert_user(1, "s1", "enc")
        self.assertTrue(self.db.get_plan_enabled(1))

        first = self.db.add_plan_entry(
            1, 0, 3, "Секция ОФП", "Иванов Иван Иванович", "Зал 1"
        )
        second = self.db.add_plan_entry(1, 0, 4)
        self.assertEqual(first.weekday, 0)
        self.assertEqual(first.pair, 3)
        self.assertEqual(first.title, "Секция ОФП")
        self.assertEqual(first.teacher, "Иванов Иван Иванович")
        self.assertEqual(first.place, "Зал 1")
        self.assertEqual(second.priority, 2)
        self.assertEqual(self.db.count_plan_entries(1, 0), 2)
        self.assertEqual(len(self.db.plan_entries_for_weekday(1, 0)), 2)
        self.assertIsNotNone(self.db.get_plan_entry(1, 0, 3))
        self.assertEqual(self.db.list_plan_tg_ids(), [1])
        self.assertEqual(self.db.list_user_ids(), [1])
        self.assertFalse(self.db.notice_sent(1, "2026-12-02", "d1_missing"))
        self.db.mark_notice(1, "2026-12-02", "d1_missing")
        self.assertTrue(self.db.notice_sent(1, "2026-12-02", "d1_missing"))

        updated = self.db.add_plan_entry(
            1, 0, 3, "Волейбол", "Петров Пётр Петрович", "Зал 2"
        )
        self.assertEqual(updated.id, first.id)
        self.assertEqual(updated.title, "Волейбол")
        self.assertEqual(updated.teacher, "Петров Пётр Петрович")
        self.assertEqual(updated.place, "Зал 2")
        self.assertEqual(updated.priority, first.priority)
        self.assertEqual(self.db.count_plan_entries(1, 0), 2)

        self.db.set_plan_enabled(1, False)
        self.assertFalse(self.db.get_plan_enabled(1))

        self.db.delete_plan_entry(1, first.id)
        self.assertIsNone(self.db.get_plan_entry(1, 0, 3))
        self.assertEqual(len(self.db.list_plan_entries(1)), 1)

        self.db.delete_plan_entries(1)
        self.assertEqual(self.db.list_plan_entries(1), [])

    def test_spot_retry(self) -> None:
        self.db.upsert_user(1, "s1", "enc")
        entry = self.db.add_plan_entry(
            1, 2, 3, "Секция ОФП", "Иванов Иван Иванович", "Зал 1"
        )
        retry = self.db.add_spot_retry(
            1,
            "plan",
            entry.id,
            "",
            "2026-12-16",
            "10:50",
            "12:20",
            3,
            "Секция ОФП",
            "Иванов Иван Иванович",
            "Зал 1",
            2,
            "нет мест",
        )
        self.assertEqual(retry.status, "pending")
        self.assertEqual(retry.attempts, 0)
        self.assertEqual(len(self.db.list_spot_retries(1, "pending")), 1)
        self.assertIsNotNone(
            self.db.get_spot_retry_by_source(
                1, "plan", entry.id, "2026-12-16", 3
            )
        )
        due = self.db.list_due_spot_retries("2999-01-01T00:00:00+00:00")
        self.assertEqual([item.id for item in due], [retry.id])

        self.db.reschedule_spot_retry(retry.id, 2, "нет мест")
        self.assertEqual(self.db.get_spot_retry(retry.id).attempts, 1)
        self.db.set_spot_retry_status(retry.id, "booked")
        self.assertEqual(self.db.get_spot_retry(retry.id).status, "booked")

        self.db.delete_plan_entry(1, entry.id)
        self.assertIsNone(self.db.get_spot_retry(retry.id))

        second = self.db.add_plan_entry(1, 2, 4)
        self.db.add_spot_retry(
            1,
            "plan",
            second.id,
            "",
            "2026-12-16",
            "13:00",
            "14:30",
            4,
            "Секция ОФП",
            "",
            "",
            2,
        )
        self.db.set_plan_enabled(1, False)
        self.assertEqual(self.db.list_spot_retries(1, "pending"), [])

    def test_screen_message(self) -> None:
        self.db.set_screen_message(1, 100)
        self.assertEqual(self.db.get_screen_message(1), 100)
        self.db.set_screen_message(1, 200)
        self.assertEqual(self.db.get_screen_message(1), 200)
        self.db.clear_screen_message(1)
        self.assertIsNone(self.db.get_screen_message(1))

        self.db.upsert_user(1, "s1", "enc")
        self.db.set_screen_message(1, 300)
        self.db.delete_user(1)
        self.assertIsNone(self.db.get_screen_message(1))

    def test_menu_message(self) -> None:
        self.db.set_menu_message(1, 100)
        self.assertEqual(self.db.get_menu_message(1), 100)
        self.db.set_menu_message(1, 200)
        self.assertEqual(self.db.get_menu_message(1), 200)
        self.db.clear_menu_message(1)
        self.assertIsNone(self.db.get_menu_message(1))

        self.db.upsert_user(1, "s1", "enc")
        self.db.set_menu_message(1, 300)
        self.db.delete_user(1)
        self.assertIsNone(self.db.get_menu_message(1))


if __name__ == "__main__":
    unittest.main()
