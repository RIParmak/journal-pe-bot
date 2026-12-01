"""Клиент и парсеры journal.unn.ru (раздел «Секции»)."""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta

import requests
from bs4 import BeautifulSoup

BASE_URL = "https://journal.unn.ru"

PAIR_TIMES: dict[int, tuple[str, str]] = {
    1: ("07:30", "09:00"),
    2: ("09:10", "10:40"),
    3: ("10:50", "12:20"),
    4: ("13:00", "14:30"),
    5: ("14:40", "16:10"),
    6: ("16:20", "17:50"),
    7: ("18:00", "19:30"),
}

COLOR_STATUS = {
    "#e6f5d7": "booked",
    "#b0e0e6": "available",
    "#ffe4c4": "unavailable",
}

STATUS_BOOKED = "booked"
STATUS_AVAILABLE = "available"
STATUS_UNAVAILABLE = "unavailable"
STATUS_UNKNOWN = "unknown"


class JournalError(Exception):
    """Ошибка при работе с сайтом журнала."""


class AuthError(JournalError):
    """Не удалось войти или сессия истекла."""


@dataclass(frozen=True)
class Lesson:
    oid: str
    date: date
    pair: int
    start: str
    end: str
    title: str
    status: str
    color: str = ""


@dataclass(frozen=True)
class LessonInfo:
    oid: str
    title: str
    date: date | None
    start: str
    end: str
    teacher: str
    place: str
    can_book: bool
    can_cancel: bool
    message: str
    stats: dict[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class HistoryItem:
    date: date
    start: str
    end: str
    title: str
    teacher: str
    place: str
    mark: str


@dataclass(frozen=True)
class HistorySummary:
    semester: str
    plan_total: int
    attended: int
    missed: int
    remaining: int
    section_attended: int = 0
    fizkultura_attended: int = 0


@dataclass(frozen=True)
class SetResult:
    ok: bool
    message: str
    action: str


def pair_for_time(value: str) -> int:
    for pair, (start, _end) in PAIR_TIMES.items():
        if start == value:
            return pair
    return 0


def _table_rows(container) -> dict[str, str]:
    rows: dict[str, str] = {}
    if container is None:
        return rows
    for tr in container.find_all("tr"):
        cells = tr.find_all(["td", "th"])
        if len(cells) < 2:
            continue
        label = cells[0].get_text(" ", strip=True).rstrip(":").strip()
        value = cells[1].get_text(" ", strip=True)
        if label:
            rows[label] = value
    return rows


def _pick(rows: dict[str, str], prefix: str) -> str:
    wanted = prefix.lower()
    for key, value in rows.items():
        if key.lower().startswith(wanted):
            return value
    return ""


def parse_schedule_html(html: str, week_start_date: date) -> list[Lesson]:
    soup = BeautifulSoup(html, "html.parser")
    week = soup.find("div", class_="timetable-week")
    if week is None:
        return []
    columns = week.find_all("div", class_="timetable-column")
    lessons: list[Lesson] = []
    for index, column in enumerate(columns[:7]):
        lesson_date = week_start_date + timedelta(days=index)
        content = column.find("div", class_="timetable-column-content")
        if content is None:
            continue
        for item in content.find_all("div", class_="timetable-item"):
            anchor = item.find("a", class_="timetable-title")
            if anchor is None:
                continue
            match = re.search(r"getpopup\(\s*(\d+)\s*\)", anchor.get("onclick") or "")
            if not match:
                continue
            style = " ".join(
                part for part in (anchor.get("style") or "", item.get("style") or "") if part
            )
            top_match = re.search(r"top\s*:\s*(-?\d+)px", style)
            top = int(top_match.group(1)) if top_match else 0
            pair = top // 55 + 1
            pair = max(1, min(7, pair))
            color_match = re.search(
                r"background(?:-color)?\s*:\s*(#[0-9a-fA-F]{3,8})", style
            )
            color = color_match.group(1).lower() if color_match else ""
            start, end = PAIR_TIMES.get(pair, ("", ""))
            lessons.append(
                Lesson(
                    oid=match.group(1),
                    date=lesson_date,
                    pair=pair,
                    start=start,
                    end=end,
                    title=anchor.get_text(" ", strip=True),
                    status=COLOR_STATUS.get(color, STATUS_UNKNOWN),
                    color=color,
                )
            )
    return lessons


def parse_eventinfo_html(html: str, oid: str = "") -> LessonInfo | None:
    soup = BeautifulSoup(html, "html.parser")
    main = soup.find(id="main")
    sect = soup.find(id="sect")
    if main is None and sect is None:
        return None

    rows = _table_rows(main)
    title = _pick(rows, "Название предмета")
    datetime_raw = _pick(rows, "Дата и время")
    teacher = _pick(rows, "Преподаватель")
    place = _pick(rows, "Место проведения")

    lesson_date: date | None = None
    start = end = ""
    match = re.search(
        r"(\d{2})\.(\d{2})\.(\d{4})\s+(\d{2}:\d{2})\s*-\s*(\d{2}:\d{2})",
        datetime_raw,
    )
    if match:
        lesson_date = date(int(match.group(3)), int(match.group(2)), int(match.group(1)))
        start, end = match.group(4), match.group(5)

    can_book = can_cancel = False
    control = None
    if sect is not None:
        control = sect.find(attrs={"onclick": re.compile(r"setsection", re.I)})
    if control is not None:
        button_match = re.search(
            r"setsection\(\s*(\d+)\s*,\s*'([^']*)'\s*,\s*(\d+)\s*\)",
            control.get("onclick") or "",
        )
        if button_match:
            action = button_match.group(3)
            can_book = action == "0"
            can_cancel = action == "1"

    messages: list[str] = []
    if sect is not None:
        for element in sect.find_all(style=True):
            style = (element.get("style") or "").lower().replace(" ", "")
            if "#f00" in style or "rgb(255,0,0)" in style:
                text = element.get_text(" ", strip=True)
                if text and text not in messages:
                    messages.append(text)

    return LessonInfo(
        oid=oid,
        title=title,
        date=lesson_date,
        start=start,
        end=end,
        teacher=teacher,
        place=place,
        can_book=can_book,
        can_cancel=can_cancel,
        message=" ".join(messages),
        stats=_table_rows(sect),
    )


def parse_history_html(html: str) -> list[HistoryItem]:
    soup = BeautifulSoup(html, "html.parser")
    legend = soup.find(id="legend")
    if legend is None:
        return []
    table = legend.find("table")
    container = str(table) if table is not None else str(legend)
    cells = re.findall(r"<td\b[^>]*>(.*?)</td>", container, flags=re.S | re.I)
    values = [BeautifulSoup(cell, "html.parser").get_text(" ", strip=True) for cell in cells]
    items: list[HistoryItem] = []
    for index in range(0, len(values) - 4, 5):
        datetime_raw, title, teacher, place, mark = values[index:index + 5]
        match = re.match(
            r"(\d{4}-\d{2}-\d{2}|\d{2}\.\d{2}\.\d{4})\s+"
            r"(\d{2}:\d{2})\s*-\s*(\d{2}:\d{2})",
            datetime_raw,
        )
        if not match:
            continue
        date_raw, start, end = match.groups()
        try:
            lesson_date = date.fromisoformat(date_raw)
        except ValueError:
            lesson_date = datetime.strptime(date_raw, "%d.%m.%Y").date()
        items.append(
            HistoryItem(
                date=lesson_date,
                start=start,
                end=end,
                title=title,
                teacher=teacher,
                place=place,
                mark=mark,
            )
        )
    return items


def parse_history_summary_html(html: str) -> HistorySummary:
    soup = BeautifulSoup(html, "html.parser")
    semester = ""
    active = soup.select_one("a.nav-link.active")
    if active is not None:
        semester = active.get_text(" ", strip=True)
    cards: dict[str, str] = {}
    for card in soup.find_all(class_="card"):
        title = card.find(class_="card-title")
        counter = card.find(class_="counter")
        if title is None or counter is None:
            continue
        label = title.get_text(" ", strip=True).rstrip(":").strip()
        if label and label not in cards:
            cards[label] = counter.get_text(" ", strip=True)

    def number(label: str) -> int:
        match = re.search(r"\d+", cards.get(label, ""))
        return int(match.group()) if match else 0

    attended_raw = cards.get("Посетил всего", "")
    section_match = re.search(r"Секция\s+(\d+)", attended_raw)
    fizkultura_match = re.search(r"Физкультура\s+(\d+)", attended_raw)
    return HistorySummary(
        semester=semester,
        plan_total=number("Занятий по учебному плану"),
        attended=number("Посетил всего"),
        missed=number("Пропущено"),
        remaining=number("Осталось посетить занятий"),
        section_attended=int(section_match.group(1)) if section_match else 0,
        fizkultura_attended=(
            int(fizkultura_match.group(1)) if fizkultura_match else 0
        ),
    )


def parse_setsection_response(text: str) -> SetResult:
    clean = (text or "").strip()
    if "Успешно добавлено" in clean:
        return SetResult(ok=True, message="Запись добавлена", action="book")
    if "Успешно удалено" in clean:
        return SetResult(ok=True, message="Запись удалена", action="cancel")
    return SetResult(ok=False, message=clean or "Сайт не подтвердил операцию", action="unknown")


class JournalClient:
    """Сессия одного студента. Потокобезопасна: запросы сериализуются."""

    def __init__(
        self,
        login: str,
        password: str,
        base_url: str = BASE_URL,
        timeout: int = 20,
    ) -> None:
        self.login_name = login
        self._password = password
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._lock = threading.RLock()
        self._authed = False
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/131.0 Safari/537.36"
                ),
                "Referer": f"{self.base_url}/section/",
                "X-Requested-With": "XMLHttpRequest",
                "Accept-Language": "ru-RU,ru;q=0.9",
            }
        )

    def __repr__(self) -> str:
        return f"JournalClient(login={self.login_name!r})"

    def login(self) -> None:
        with self._lock:
            try:
                response = self.session.post(
                    f"{self.base_url}/auth.php",
                    data={"login": self.login_name, "password": self._password},
                    timeout=self.timeout,
                )
            except requests.RequestException as exc:
                raise JournalError(f"Ошибка связи с сайтом: {exc}") from exc
            text = response.text.strip()
            if response.status_code != 200 or not text.endswith("OK"):
                raise AuthError("Не удалось войти. Проверьте логин и пароль.")
            if not self.session.cookies.get("login") or not self.session.cookies.get("hash"):
                raise AuthError("Сайт не выдал сессию. Попробуйте ещё раз.")
            self._authed = True

    def _request(self, method: str, path: str, data: dict | None = None) -> requests.Response:
        url = f"{self.base_url}{path}"
        with self._lock:
            if not self._authed:
                self.login()
            for attempt in range(2):
                try:
                    response = self.session.request(
                        method, url, data=data, timeout=self.timeout, allow_redirects=True
                    )
                except requests.RequestException as exc:
                    raise JournalError(f"Ошибка связи с сайтом: {exc}") from exc
                if response.status_code != 200:
                    raise JournalError(f"Сайт вернул код {response.status_code}.")
                if "/login.php" in response.url:
                    if attempt == 0:
                        self._authed = False
                        self.login()
                        continue
                    raise AuthError("Сессия истекла. Войдите заново: /start")
                return response
        raise JournalError("Не удалось выполнить запрос.")

    def schedule(self, week_start_date: date) -> list[Lesson]:
        data = {
            "section": "0",
            "lec": "0",
            "zd": "0",
            "stud": self.login_name,
            "date": week_start_date.isoformat(),
            "type": "2",
            "view": "0",
            "lang": "ru",
            "wid": "1920",
        }
        for attempt in range(2):
            response = self._request("POST", "/section/schedule.php", data)
            if "timetable-week" in response.text:
                return parse_schedule_html(response.text, week_start_date)
            self._authed = False
        raise JournalError("Не удалось разобрать расписание. Попробуйте позже.")

    def eventinfo(self, oid: str) -> LessonInfo:
        for attempt in range(2):
            response = self._request(
                "POST", "/section/eventinfo.php", {"oid": str(oid), "lang": "ru"}
            )
            info = parse_eventinfo_html(response.text, str(oid))
            if info is not None:
                return info
            self._authed = False
        raise JournalError("Не удалось загрузить карточку занятия.")

    def setsection(self, oid: str, typesect: int) -> SetResult:
        response = self._request(
            "POST",
            "/section/setsection.php",
            {
                "raspid": str(oid),
                "userid": self.login_name,
                "typesect": str(typesect),
                "lang": "ru",
            },
        )
        return parse_setsection_response(response.text)

    def overview(self) -> tuple[HistorySummary, list[HistoryItem]]:
        for attempt in range(2):
            response = self._request("GET", "/section/")
            if 'id="legend"' in response.text:
                return (
                    parse_history_summary_html(response.text),
                    parse_history_html(response.text),
                )
            self._authed = False
        raise JournalError("Не удалось загрузить список записей.")

    def history(self) -> list[HistoryItem]:
        return self.overview()[1]

    def find_oid(self, lesson_date: date, start: str) -> str | None:
        monday = lesson_date - timedelta(days=lesson_date.weekday())
        lessons = self.schedule(monday)
        matches = [
            lesson
            for lesson in lessons
            if lesson.date == lesson_date and lesson.start == start
        ]
        if not matches:
            return None
        for lesson in matches:
            if lesson.status == STATUS_BOOKED:
                return lesson.oid
        return matches[0].oid

    def count_booked_on_date(self, lesson_date: date) -> int:
        monday = lesson_date - timedelta(days=lesson_date.weekday())
        lessons = self.schedule(monday)
        return sum(
            1
            for lesson in lessons
            if lesson.date == lesson_date and lesson.status == STATUS_BOOKED
        )
