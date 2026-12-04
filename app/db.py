"""SQLite-хранилище пользователей и автозаписей."""

from __future__ import annotations

import sqlite3
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path


@dataclass(frozen=True)
class User:
    tg_id: int
    login: str
    password_enc: str


@dataclass(frozen=True)
class Watch:
    id: int
    tg_id: int
    oid: str
    lesson_date: str
    start_time: str
    end_time: str
    pair: int
    title: str
    teacher: str
    place: str
    status: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class SpotRetry:
    id: int
    tg_id: int
    source: str
    source_id: int
    oid: str
    lesson_date: str
    start_time: str
    end_time: str
    pair: int
    title: str
    teacher: str
    place: str
    status: str
    attempts: int
    next_check_at: str
    last_error: str
    created_at: str
    updated_at: str


@dataclass(frozen=True)
class PlanEntry:
    id: int
    tg_id: int
    weekday: int
    pair: int
    title: str
    teacher: str
    place: str
    priority: int
    created_at: str
    updated_at: str


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _utc_after(hours: int) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(
        timespec="seconds"
    )


def _spot_retry(row: sqlite3.Row) -> SpotRetry:
    return SpotRetry(
        id=row["id"],
        tg_id=row["tg_id"],
        source=row["source"],
        source_id=row["source_id"],
        oid=row["oid"] or "",
        lesson_date=row["lesson_date"],
        start_time=row["start_time"],
        end_time=row["end_time"],
        pair=row["pair"],
        title=row["title"] or "",
        teacher=row["teacher"] or "",
        place=row["place"] or "",
        status=row["status"],
        attempts=row["attempts"],
        next_check_at=row["next_check_at"],
        last_error=row["last_error"] or "",
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _plan_entry(row: sqlite3.Row) -> PlanEntry:
    return PlanEntry(
        id=row["id"],
        tg_id=row["tg_id"],
        weekday=row["weekday"],
        pair=row["pair"],
        title=row["title"] or "",
        teacher=row["teacher"] or "",
        place=row["place"] or "",
        priority=row["priority"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _watch(row: sqlite3.Row) -> Watch:
    return Watch(
        id=row["id"],
        tg_id=row["tg_id"],
        oid=row["oid"],
        lesson_date=row["lesson_date"],
        start_time=row["start_time"],
        end_time=row["end_time"],
        pair=row["pair"],
        title=row["title"],
        teacher=row["teacher"] or "",
        place=row["place"] or "",
        status=row["status"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class Database:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")

    def init(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    tg_id        INTEGER PRIMARY KEY,
                    login        TEXT NOT NULL,
                    password_enc TEXT NOT NULL,
                    created_at   TEXT NOT NULL,
                    updated_at   TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS watches (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    tg_id       INTEGER NOT NULL,
                    oid         TEXT NOT NULL,
                    lesson_date TEXT NOT NULL,
                    start_time  TEXT NOT NULL,
                    end_time    TEXT NOT NULL,
                    pair        INTEGER NOT NULL,
                    title       TEXT NOT NULL,
                    teacher     TEXT NOT NULL DEFAULT '',
                    place       TEXT NOT NULL DEFAULT '',
                    status      TEXT NOT NULL DEFAULT 'pending',
                    created_at  TEXT NOT NULL,
                    updated_at  TEXT NOT NULL,
                    UNIQUE (tg_id, oid),
                    FOREIGN KEY (tg_id) REFERENCES users (tg_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_watches_tg_status
                    ON watches (tg_id, status);
                CREATE INDEX IF NOT EXISTS idx_watches_status
                    ON watches (status);

                CREATE TABLE IF NOT EXISTS plans (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    tg_id       INTEGER NOT NULL,
                    weekday     INTEGER NOT NULL,
                    pair        INTEGER NOT NULL,
                    title       TEXT NOT NULL DEFAULT '',
                    teacher     TEXT NOT NULL DEFAULT '',
                    place       TEXT NOT NULL DEFAULT '',
                    priority    INTEGER NOT NULL DEFAULT 0,
                    created_at  TEXT NOT NULL,
                    updated_at  TEXT NOT NULL,
                    UNIQUE (tg_id, weekday, pair),
                    FOREIGN KEY (tg_id) REFERENCES users (tg_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_plans_tg
                    ON plans (tg_id, weekday, priority);

                CREATE TABLE IF NOT EXISTS plan_settings (
                    tg_id      INTEGER PRIMARY KEY,
                    enabled    INTEGER NOT NULL DEFAULT 1,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (tg_id) REFERENCES users (tg_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS notices (
                    tg_id       INTEGER NOT NULL,
                    notice_date TEXT NOT NULL,
                    kind        TEXT NOT NULL,
                    sent_at     TEXT NOT NULL,
                    PRIMARY KEY (tg_id, notice_date, kind),
                    FOREIGN KEY (tg_id) REFERENCES users (tg_id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS spot_retries (
                    id            INTEGER PRIMARY KEY AUTOINCREMENT,
                    tg_id         INTEGER NOT NULL,
                    source        TEXT NOT NULL,
                    source_id     INTEGER NOT NULL DEFAULT 0,
                    oid           TEXT NOT NULL DEFAULT '',
                    lesson_date   TEXT NOT NULL,
                    start_time    TEXT NOT NULL,
                    end_time      TEXT NOT NULL,
                    pair          INTEGER NOT NULL,
                    title         TEXT NOT NULL DEFAULT '',
                    teacher       TEXT NOT NULL DEFAULT '',
                    place         TEXT NOT NULL DEFAULT '',
                    status        TEXT NOT NULL DEFAULT 'pending',
                    attempts      INTEGER NOT NULL DEFAULT 0,
                    next_check_at TEXT NOT NULL,
                    last_error    TEXT NOT NULL DEFAULT '',
                    created_at    TEXT NOT NULL,
                    updated_at    TEXT NOT NULL,
                    UNIQUE (tg_id, source, source_id, lesson_date, pair),
                    FOREIGN KEY (tg_id) REFERENCES users (tg_id) ON DELETE CASCADE
                );

                CREATE INDEX IF NOT EXISTS idx_spot_retries_due
                    ON spot_retries (status, next_check_at);
                CREATE INDEX IF NOT EXISTS idx_spot_retries_tg
                    ON spot_retries (tg_id, status);

                CREATE TABLE IF NOT EXISTS screen_messages (
                    tg_id      INTEGER PRIMARY KEY,
                    message_id INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS menu_messages (
                    tg_id      INTEGER PRIMARY KEY,
                    message_id INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                );
                """
            )
            columns = {
                row["name"]
                for row in self._conn.execute("PRAGMA table_info(plans)").fetchall()
            }
            for column in ("title", "teacher", "place"):
                if column not in columns:
                    self._conn.execute(
                        f"ALTER TABLE plans ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                    )
            self._conn.commit()

    # --- users ---------------------------------------------------------

    def get_user(self, tg_id: int) -> User | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT tg_id, login, password_enc FROM users WHERE tg_id = ?",
                (tg_id,),
            ).fetchone()
        if row is None:
            return None
        return User(tg_id=row["tg_id"], login=row["login"], password_enc=row["password_enc"])

    def upsert_user(self, tg_id: int, login: str, password_enc: str) -> None:
        now = _utc_now()
        with self._lock:
            old = self._conn.execute(
                "SELECT login FROM users WHERE tg_id = ?", (tg_id,)
            ).fetchone()
            if old is not None and old["login"] != login:
                self._conn.execute("DELETE FROM watches WHERE tg_id = ?", (tg_id,))
                self._conn.execute("DELETE FROM plans WHERE tg_id = ?", (tg_id,))
                self._conn.execute("DELETE FROM plan_settings WHERE tg_id = ?", (tg_id,))
                self._conn.execute("DELETE FROM notices WHERE tg_id = ?", (tg_id,))
                self._conn.execute("DELETE FROM spot_retries WHERE tg_id = ?", (tg_id,))
                self._conn.execute("DELETE FROM screen_messages WHERE tg_id = ?", (tg_id,))
                self._conn.execute("DELETE FROM menu_messages WHERE tg_id = ?", (tg_id,))
            self._conn.execute(
                """
                INSERT INTO users (tg_id, login, password_enc, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT (tg_id) DO UPDATE SET
                    login = excluded.login,
                    password_enc = excluded.password_enc,
                    updated_at = excluded.updated_at
                """,
                (tg_id, login, password_enc, now, now),
            )
            self._conn.commit()

    def delete_user(self, tg_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM watches WHERE tg_id = ?", (tg_id,))
            self._conn.execute("DELETE FROM plans WHERE tg_id = ?", (tg_id,))
            self._conn.execute("DELETE FROM plan_settings WHERE tg_id = ?", (tg_id,))
            self._conn.execute("DELETE FROM notices WHERE tg_id = ?", (tg_id,))
            self._conn.execute("DELETE FROM spot_retries WHERE tg_id = ?", (tg_id,))
            self._conn.execute("DELETE FROM screen_messages WHERE tg_id = ?", (tg_id,))
            self._conn.execute("DELETE FROM menu_messages WHERE tg_id = ?", (tg_id,))
            self._conn.execute("DELETE FROM users WHERE tg_id = ?", (tg_id,))
            self._conn.commit()

    # --- watches -------------------------------------------------------

    def add_watch(
        self,
        tg_id: int,
        oid: str,
        lesson_date: str,
        start_time: str,
        end_time: str,
        pair: int,
        title: str,
        teacher: str = "",
        place: str = "",
    ) -> Watch:
        now = _utc_now()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO watches (
                    tg_id, oid, lesson_date, start_time, end_time, pair,
                    title, teacher, place, status, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, ?)
                ON CONFLICT (tg_id, oid) DO UPDATE SET
                    lesson_date = excluded.lesson_date,
                    start_time = excluded.start_time,
                    end_time = excluded.end_time,
                    pair = excluded.pair,
                    title = excluded.title,
                    teacher = excluded.teacher,
                    place = excluded.place,
                    status = 'pending',
                    updated_at = excluded.updated_at
                """,
                (
                    tg_id, str(oid), lesson_date, start_time, end_time, int(pair),
                    title, teacher or "", place or "", now, now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM watches WHERE tg_id = ? AND oid = ?",
                (tg_id, str(oid)),
            ).fetchone()
        assert row is not None
        return _watch(row)

    def get_watch(self, watch_id: int) -> Watch | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM watches WHERE id = ?", (watch_id,)
            ).fetchone()
        return _watch(row) if row else None

    def get_watch_by_oid(self, tg_id: int, oid: str) -> Watch | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM watches WHERE tg_id = ? AND oid = ?",
                (tg_id, str(oid)),
            ).fetchone()
        return _watch(row) if row else None

    def list_watches(self, tg_id: int, status: str | None = None) -> list[Watch]:
        query = "SELECT * FROM watches WHERE tg_id = ?"
        params: list[object] = [tg_id]
        if status is not None:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY lesson_date, start_time, id"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [_watch(row) for row in rows]

    def list_pending_watches(self) -> list[Watch]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM watches WHERE status = 'pending' ORDER BY lesson_date, start_time"
            ).fetchall()
        return [_watch(row) for row in rows]

    def update_watch_status(self, watch_id: int, status: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE watches SET status = ?, updated_at = ? WHERE id = ?",
                (status, _utc_now(), watch_id),
            )
            self._conn.commit()

    def update_watch_status_by_oid(self, tg_id: int, oid: str, status: str) -> None:
        """Обновить статус автозаписи по занятию."""
        with self._lock:
            self._conn.execute(
                "UPDATE watches SET status = ?, updated_at = ? WHERE tg_id = ? AND oid = ?",
                (status, _utc_now(), tg_id, str(oid)),
            )
            self._conn.commit()

    def delete_watch(self, watch_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM watches WHERE id = ?", (watch_id,))
            self._conn.execute(
                "DELETE FROM spot_retries WHERE source = 'watch' AND source_id = ?",
                (watch_id,),
            )
            self._conn.commit()

    def delete_watches(self, tg_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM watches WHERE tg_id = ?", (tg_id,))
            self._conn.execute(
                "DELETE FROM spot_retries WHERE tg_id = ? AND source = 'watch'",
                (tg_id,),
            )
            self._conn.commit()

    # --- plan ----------------------------------------------------------

    def list_plan_entries(self, tg_id: int) -> list[PlanEntry]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM plans WHERE tg_id = ? ORDER BY weekday, priority, id",
                (tg_id,),
            ).fetchall()
        return [_plan_entry(row) for row in rows]

    def plan_entries_for_weekday(self, tg_id: int, weekday: int) -> list[PlanEntry]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM plans WHERE tg_id = ? AND weekday = ? "
                "ORDER BY priority, id",
                (tg_id, weekday),
            ).fetchall()
        return [_plan_entry(row) for row in rows]

    def get_plan_entry(self, tg_id: int, weekday: int, pair: int) -> PlanEntry | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM plans WHERE tg_id = ? AND weekday = ? AND pair = ?",
                (tg_id, weekday, pair),
            ).fetchone()
        return _plan_entry(row) if row else None

    def count_plan_entries(self, tg_id: int, weekday: int) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT COUNT(*) AS n FROM plans WHERE tg_id = ? AND weekday = ?",
                (tg_id, weekday),
            ).fetchone()
        return int(row["n"]) if row else 0

    def add_plan_entry(
        self,
        tg_id: int,
        weekday: int,
        pair: int,
        title: str = "",
        teacher: str = "",
        place: str = "",
    ) -> PlanEntry:
        now = _utc_now()
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(MAX(priority), 0) AS p FROM plans "
                "WHERE tg_id = ? AND weekday = ?",
                (tg_id, weekday),
            ).fetchone()
            priority = int(row["p"]) + 1 if row else 1
            self._conn.execute(
                """
                INSERT INTO plans (
                    tg_id, weekday, pair, title, teacher, place,
                    priority, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (tg_id, weekday, pair) DO UPDATE SET
                    title = excluded.title,
                    teacher = excluded.teacher,
                    place = excluded.place,
                    updated_at = excluded.updated_at
                """,
                (tg_id, weekday, pair, title, teacher, place, priority, now, now),
            )
            self._conn.commit()
            row = self._conn.execute(
                "SELECT * FROM plans WHERE tg_id = ? AND weekday = ? AND pair = ?",
                (tg_id, weekday, pair),
            ).fetchone()
        assert row is not None
        return _plan_entry(row)

    def delete_plan_entry(self, tg_id: int, entry_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM plans WHERE id = ? AND tg_id = ?", (entry_id, tg_id)
            )
            self._conn.execute(
                """
                DELETE FROM spot_retries
                WHERE tg_id = ? AND source = 'plan' AND source_id = ?
                """,
                (tg_id, entry_id),
            )
            self._conn.commit()

    def delete_plan_entries(self, tg_id: int) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM plans WHERE tg_id = ?", (tg_id,))
            self._conn.execute(
                "DELETE FROM spot_retries WHERE tg_id = ? AND source = 'plan'",
                (tg_id,),
            )
            self._conn.commit()

    def get_plan_enabled(self, tg_id: int) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT enabled FROM plan_settings WHERE tg_id = ?", (tg_id,)
            ).fetchone()
        return bool(row["enabled"]) if row else True

    def set_plan_enabled(self, tg_id: int, enabled: bool) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO plan_settings (tg_id, enabled, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT (tg_id) DO UPDATE SET
                    enabled = excluded.enabled,
                    updated_at = excluded.updated_at
                """,
                (tg_id, 1 if enabled else 0, _utc_now()),
            )
            if not enabled:
                self._conn.execute(
                    "DELETE FROM spot_retries WHERE tg_id = ? AND source = 'plan'",
                    (tg_id,),
                )
            self._conn.commit()

    def list_plan_tg_ids(self) -> list[int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT DISTINCT tg_id FROM plans ORDER BY tg_id"
            ).fetchall()
        return [int(row["tg_id"]) for row in rows]

    def list_user_ids(self) -> list[int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT tg_id FROM users ORDER BY tg_id"
            ).fetchall()
        return [int(row["tg_id"]) for row in rows]

    # --- служебные уведомления -----------------------------------------

    def notice_sent(self, tg_id: int, notice_date: str, kind: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM notices WHERE tg_id = ? AND notice_date = ? AND kind = ?",
                (tg_id, notice_date, kind),
            ).fetchone()
        return row is not None

    def mark_notice(self, tg_id: int, notice_date: str, kind: str) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO notices (tg_id, notice_date, kind, sent_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT (tg_id, notice_date, kind) DO UPDATE SET
                    sent_at = excluded.sent_at
                """,
                (tg_id, notice_date, kind, _utc_now()),
            )
            self._conn.commit()

    # --- последнее сообщение-экран -------------------------------------

    def get_screen_message(self, tg_id: int) -> int | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT message_id FROM screen_messages WHERE tg_id = ?",
                (tg_id,),
            ).fetchone()
        return int(row["message_id"]) if row else None

    def set_screen_message(self, tg_id: int, message_id: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO screen_messages (tg_id, message_id, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT (tg_id) DO UPDATE SET
                    message_id = excluded.message_id,
                    updated_at = excluded.updated_at
                """,
                (tg_id, message_id, _utc_now()),
            )
            self._conn.commit()

    def clear_screen_message(self, tg_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM screen_messages WHERE tg_id = ?", (tg_id,)
            )
            self._conn.commit()

    # --- последнее меню (якорь клавиатуры) -----------------------------

    def get_menu_message(self, tg_id: int) -> int | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT message_id FROM menu_messages WHERE tg_id = ?",
                (tg_id,),
            ).fetchone()
        return int(row["message_id"]) if row else None

    def set_menu_message(self, tg_id: int, message_id: int) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO menu_messages (tg_id, message_id, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT (tg_id) DO UPDATE SET
                    message_id = excluded.message_id,
                    updated_at = excluded.updated_at
                """,
                (tg_id, message_id, _utc_now()),
            )
            self._conn.commit()

    def clear_menu_message(self, tg_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM menu_messages WHERE tg_id = ?", (tg_id,)
            )
            self._conn.commit()

    # --- наблюдение за освободившимися местами -------------------------

    def add_spot_retry(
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
        hours: int,
        last_error: str = "",
    ) -> SpotRetry:
        now = _utc_now()
        next_at = _utc_after(max(1, hours))
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO spot_retries (
                    tg_id, source, source_id, oid, lesson_date, start_time,
                    end_time, pair, title, teacher, place, status, attempts,
                    next_check_at, last_error, created_at, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?, ?)
                ON CONFLICT (tg_id, source, source_id, lesson_date, pair)
                DO NOTHING
                """,
                (
                    tg_id, source, source_id, str(oid or ""), lesson_date,
                    start_time, end_time, int(pair), title, teacher or "",
                    place or "", next_at, last_error, now, now,
                ),
            )
            self._conn.commit()
            row = self._conn.execute(
                """
                SELECT * FROM spot_retries
                WHERE tg_id = ? AND source = ? AND source_id = ?
                  AND lesson_date = ? AND pair = ?
                """,
                (tg_id, source, source_id, lesson_date, int(pair)),
            ).fetchone()
        assert row is not None
        return _spot_retry(row)

    def get_spot_retry(self, retry_id: int) -> SpotRetry | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM spot_retries WHERE id = ?", (retry_id,)
            ).fetchone()
        return _spot_retry(row) if row else None

    def get_spot_retry_by_source(
        self,
        tg_id: int,
        source: str,
        source_id: int,
        lesson_date: str,
        pair: int,
    ) -> SpotRetry | None:
        with self._lock:
            row = self._conn.execute(
                """
                SELECT * FROM spot_retries
                WHERE tg_id = ? AND source = ? AND source_id = ?
                  AND lesson_date = ? AND pair = ?
                """,
                (tg_id, source, source_id, lesson_date, int(pair)),
            ).fetchone()
        return _spot_retry(row) if row else None

    def list_spot_retries(
        self, tg_id: int, status: str | None = None
    ) -> list[SpotRetry]:
        query = "SELECT * FROM spot_retries WHERE tg_id = ?"
        params: list[object] = [tg_id]
        if status is not None:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY lesson_date, start_time, id"
        with self._lock:
            rows = self._conn.execute(query, params).fetchall()
        return [_spot_retry(row) for row in rows]

    def list_due_spot_retries(self, now_iso: str) -> list[SpotRetry]:
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM spot_retries
                WHERE status = 'pending' AND next_check_at <= ?
                ORDER BY next_check_at, id
                """,
                (now_iso,),
            ).fetchall()
        return [_spot_retry(row) for row in rows]

    def set_spot_retry_status(
        self, retry_id: int, status: str, last_error: str = ""
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE spot_retries
                SET status = ?, last_error = ?, updated_at = ?
                WHERE id = ?
                """,
                (status, last_error or "", _utc_now(), retry_id),
            )
            self._conn.commit()

    def reschedule_spot_retry(
        self, retry_id: int, hours: int, last_error: str = ""
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                UPDATE spot_retries
                SET attempts = attempts + 1, next_check_at = ?,
                    last_error = ?, updated_at = ?
                WHERE id = ? AND status = 'pending'
                """,
                (_utc_after(max(1, hours)), last_error or "", _utc_now(), retry_id),
            )
            self._conn.commit()

    def delete_spot_retry(self, tg_id: int, retry_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM spot_retries WHERE id = ? AND tg_id = ?",
                (retry_id, tg_id),
            )
            self._conn.commit()

    def delete_spot_retries(self, tg_id: int) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM spot_retries WHERE tg_id = ?", (tg_id,)
            )
            self._conn.commit()

    def delete_spot_retries_for_source(
        self, tg_id: int, source: str, source_id: int
    ) -> None:
        with self._lock:
            self._conn.execute(
                """
                DELETE FROM spot_retries
                WHERE tg_id = ? AND source = ? AND source_id = ?
                """,
                (tg_id, source, source_id),
            )
            self._conn.commit()

    def delete_spot_retries_by_source(self, tg_id: int, source: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM spot_retries WHERE tg_id = ? AND source = ?",
                (tg_id, source),
            )
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
