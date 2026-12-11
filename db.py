"""База SQLite: схема, добавление новых столбцов в базу предыдущей версии, запросы."""
from __future__ import annotations

import logging
import sqlite3

log = logging.getLogger("tutor-bot")
conn: sqlite3.Connection | None = None

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS tutors(
    id INTEGER PRIMARY KEY, tg_id INTEGER NOT NULL UNIQUE, name TEXT NOT NULL,
    tz TEXT NOT NULL DEFAULT 'Europe/Moscow', evening_time TEXT NOT NULL DEFAULT '21:00',
    morning_sent TEXT, evening_sent TEXT, monthly_sent TEXT, created TEXT NOT NULL,
    blocked INTEGER NOT NULL DEFAULT 0, last_seen TEXT, username TEXT);
CREATE TABLE IF NOT EXISTS students(
    id INTEGER PRIMARY KEY, name TEXT NOT NULL, price INTEGER NOT NULL,
    duration INTEGER NOT NULL DEFAULT 60, code TEXT UNIQUE, chat_id INTEGER,
    archived INTEGER NOT NULL DEFAULT 0, tutor_id INTEGER);
CREATE TABLE IF NOT EXISTS slots(
    id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, weekday INTEGER NOT NULL,
    tm TEXT NOT NULL, since TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS slot_gen(slot_id INTEGER, day TEXT, PRIMARY KEY(slot_id, day));
CREATE TABLE IF NOT EXISTS lessons(
    id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, start TEXT NOT NULL,
    duration INTEGER NOT NULL, price INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'planned', slot_id INTEGER,
    reminded INTEGER NOT NULL DEFAULT 0, tutor_id INTEGER);
CREATE INDEX IF NOT EXISTS lessons_start ON lessons(start);
CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
"""


def init_db(path) -> sqlite3.Connection:
    global conn
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    _migrate()
    return conn


def _columns(table: str) -> set[str]:
    return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}


def _migrate():
    """Добавляет недостающие столбцы в базы предыдущих версий."""
    for table, column, decl in (("students", "tutor_id", "INTEGER"),
                                ("lessons", "tutor_id", "INTEGER"),
                                ("tutors", "blocked", "INTEGER NOT NULL DEFAULT 0"),
                                ("tutors", "last_seen", "TEXT"),
                                ("tutors", "username", "TEXT")):
        if column not in _columns(table):
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
            log.info("Миграция: в %s добавлен %s", table, column)
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS lessons_tutor_start ON lessons(tutor_id, start);
        CREATE INDEX IF NOT EXISTS students_tutor ON students(tutor_id);
        CREATE INDEX IF NOT EXISTS students_chat ON students(chat_id);
        """
    )
    conn.commit()


def utc_stamp() -> str:
    from util import utc_now
    return utc_now().isoformat(timespec="seconds")


def q(sql, *a):
    return conn.execute(sql, a).fetchall()


def q1(sql, *a):
    return conn.execute(sql, a).fetchone()


def ex(sql, *a):
    cur = conn.execute(sql, a)
    conn.commit()
    return cur.lastrowid
