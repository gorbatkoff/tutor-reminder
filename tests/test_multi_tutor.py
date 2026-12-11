"""Несколько репетиторов: регистрация, изоляция данных, общий ученик, часовые пояса, миграция."""
import asyncio
import sqlite3

import db
import scheduler
from conftest import make_lesson, make_student, make_tutor
from logic import tutor_by_tg
from tg import BTN_MY, BTN_SCHEDULE, BTN_STUDENTS

A, B, KID = 1, 2, 9  # Telegram ID: репетиторы А и Б, ученик


def keyboard_texts(markup) -> str:
    rows = (markup or {}).get("keyboard") or (markup or {}).get("inline_keyboard") or []
    return " ".join(b["text"] for row in rows for b in row)


# ───────────────────────── регистрация ─────────────────────────
def test_registration(h):
    h.msg(10, "/start")
    assert "Я репетитор" in keyboard_texts(h.last_markup(10))
    h.cb(10, "reg")
    h.msg(10, "Анна Сергеевна")
    assert "Владивосток" in keyboard_texts(h.last_markup(10))
    h.cb(10, "rtz:Asia/Vladivostok")
    t = tutor_by_tg(10)
    assert t["name"] == "Анна Сергеевна" and t["tz"] == "Asia/Vladivostok"
    assert BTN_SCHEDULE in keyboard_texts(h.last_markup(10))

    h.clear()
    h.msg(10, BTN_STUDENTS)  # меню репетитора работает
    assert "Ученики" in h.to(10)[-1]


def test_registration_rejects_unknown_timezone(h):
    h.cb(10, "reg")
    h.msg(10, "Анна")
    h.cb(10, "rtz:Europe/London")
    assert tutor_by_tg(10) is None


# ───────────────────────── изоляция данных ─────────────────────────
def test_tutor_cannot_touch_other_tutors_data(h):
    a, _ = make_tutor(A, "Анна"), make_tutor(B, "Борис")
    sid = make_student(a, "Илина", chat_id=KID)
    lid = make_lesson(a, sid, "2026-12-20 18:00")
    slot = db.ex("INSERT INTO slots(student_id, weekday, tm, since) VALUES(?, 0, '19:00', '2026-12-14')", sid)
    before_student = dict(db.q1("SELECT * FROM students WHERE id = ?", sid))
    before_lesson = dict(db.q1("SELECT * FROM lessons WHERE id = ?", lid))

    for data in (f"les:{lid}", f"lx:{lid}", f"ldel:{lid}", f"ldel!:{lid}", f"lpr:{lid}", f"lmv:{lid}", f"ev:{lid}",
                 f"al:{sid}", f"st:{sid}", f"se:{sid}:price", f"sinv:{sid}", f"sinvnew:{sid}", f"sdel:{sid}",
                 f"sdel!:{sid}", f"sts:{sid}", f"ssa:{sid}", f"ssd:{slot}"):
        h.cb(B, data)

    assert dict(db.q1("SELECT * FROM students WHERE id = ?", sid)) == before_student
    assert dict(db.q1("SELECT * FROM lessons WHERE id = ?", lid)) == before_lesson
    assert db.q1("SELECT 1 FROM slots WHERE id = ?", slot)
    assert "Илина" not in h.all_text()
    assert h.to(KID) == []  # ученику ничего не ушло

    h.clear()
    h.msg(B, BTN_STUDENTS)
    h.msg(B, BTN_SCHEDULE)
    assert "Илина" not in h.all_text()


def test_tutor_sees_own_data(h):
    a = make_tutor(A, "Анна")
    sid = make_student(a, "Илина", chat_id=KID)
    lid = make_lesson(a, sid, "2026-12-15 18:00")
    h.msg(A, BTN_SCHEDULE)
    assert "Илина" in h.to(A)[-1]
    h.cb(A, f"lx:{lid}")
    assert db.q1("SELECT status FROM lessons WHERE id = ?", lid)["status"] == "cancelled"
    note = h.to(KID)[-1]
    assert "Анна" in note and "отменено" in note  # уведомление подписано репетитором


def test_conflicts_only_within_own_schedule(h):
    a, b = make_tutor(A, "Анна"), make_tutor(B, "Борис")
    make_lesson(a, make_student(a, "Илина"), "2026-12-15 18:00")
    sid_b = make_student(b, "Пётр")
    h.cb(B, f"al:{sid_b}")
    h.cb(B, "d:2026-12-15")
    h.msg(B, "18:00")
    assert "Занятие добавлено" in h.to(B)[-1]
    assert "уже есть занятие" not in h.to(B)[-1]


# ───────────────────────── ссылки-приглашения ─────────────────────────
def test_tutor_opening_own_students_link_is_not_bound(h):
    a = make_tutor(A, "Анна")
    sid = make_student(a, "Илина", code="abc")
    h.msg(A, "/start s_abc")
    assert db.q1("SELECT chat_id FROM students WHERE id = ?", sid)["chat_id"] is None
    assert "ссылка-приглашение" in h.to(A)[-1]


def test_other_tutor_can_be_a_student(h):
    a, _ = make_tutor(A, "Анна"), make_tutor(B, "Борис")
    sid = make_student(a, "Борис-ученик", code="abc")
    make_lesson(a, sid, "2026-12-16 18:00")
    h.msg(B, "/start s_abc")
    assert db.q1("SELECT chat_id FROM students WHERE id = ?", sid)["chat_id"] == B
    assert BTN_SCHEDULE in keyboard_texts(h.last_markup(B))  # меню репетитора не подменилось
    assert any("подключился" in t for t in h.to(A))
    h.clear()
    h.msg(B, "/my")
    assert "у Анна" in h.to(B)[-1] and "16 декабря" in h.to(B)[-1]


def test_student_with_two_tutors(h):
    a, b = make_tutor(A, "Анна"), make_tutor(B, "Борис")
    s1, s2 = make_student(a, "Илина", code="c1"), make_student(b, "Илина", code="c2")
    make_lesson(a, s1, "2026-12-15 18:00")
    make_lesson(b, s2, "2026-12-17 12:00")
    h.msg(KID, "/start s_c1")
    h.msg(KID, "/start s_c2")
    h.clear()
    h.msg(KID, BTN_MY)
    text = h.to(KID)[-1]
    assert "у Анна" in text and "у Борис" in text
    assert "15 декабря" in text and "17 декабря" in text


# ───────────────────────── часовые пояса и рассылки ─────────────────────────
def test_scheduler_uses_each_tutors_timezone(h):
    # Сейчас 09:30 в Москве и 16:30 во Владивостоке.
    msk, vvo = make_tutor(A, "Анна"), make_tutor(B, "Борис", tz="Asia/Vladivostok")
    s_msk = make_student(msk, "Илина", chat_id=91)
    s_vvo = make_student(vvo, "Пётр", chat_id=92)
    make_lesson(msk, s_msk, "2026-12-14 17:00")
    vvo_lesson = make_lesson(vvo, s_vvo, "2026-12-14 17:00")

    asyncio.run(scheduler.tick())

    # Владивосток: до занятия 30 минут — напоминание, утренней сводки уже нет (после 12:00).
    assert any("Напоминание" in t and "Борис" in t for t in h.to(92))
    assert db.q1("SELECT reminded FROM lessons WHERE id = ?", vvo_lesson)["reminded"] == 1
    assert h.to(B) == []
    # Москва: 09:30 — утренняя сводка репетитору и ученику, напоминания ещё нет.
    assert any("Доброе утро" in t for t in h.to(A))
    assert any("Доброе утро" in t and "Анна" in t for t in h.to(91))
    assert not any("Напоминание" in t for t in h.to(91))

    h.clear()
    asyncio.run(scheduler.tick())  # повторно не шлёт
    assert h.sent == []


# ───────────────────────── устаревшие кнопки ─────────────────────────
def test_stale_button(h):
    make_tutor(A, "Анна")
    h.cb(A, "d:2026-12-20")
    assert any("устарела" in t for t in h.alerts())


# ───────────────────────── перенос однопользовательской базы ─────────────────────────
OLD_SCHEMA = """
CREATE TABLE students(id INTEGER PRIMARY KEY, name TEXT NOT NULL, price INTEGER NOT NULL,
    duration INTEGER NOT NULL DEFAULT 60, code TEXT UNIQUE, chat_id INTEGER, archived INTEGER NOT NULL DEFAULT 0);
CREATE TABLE slots(id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, weekday INTEGER NOT NULL,
    tm TEXT NOT NULL, since TEXT NOT NULL);
CREATE TABLE slot_gen(slot_id INTEGER, day TEXT, PRIMARY KEY(slot_id, day));
CREATE TABLE lessons(id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, start TEXT NOT NULL,
    duration INTEGER NOT NULL, price INTEGER NOT NULL, status TEXT NOT NULL DEFAULT 'planned',
    slot_id INTEGER, reminded INTEGER NOT NULL DEFAULT 0);
CREATE TABLE settings(k TEXT PRIMARY KEY, v TEXT);
INSERT INTO students(name, price, duration, code, chat_id) VALUES('Илина', 900, 45, 'abc', 111);
INSERT INTO lessons(student_id, start, duration, price) VALUES(1, '2026-12-21 19:10', 45, 900);
INSERT INTO settings VALUES('evening_time', '20:30'), ('morning_sent', '2026-12-08');
"""


def test_legacy_database_is_adopted(h, tmp_path):
    db.conn.close()
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(OLD_SCHEMA)
    old.close()

    db.init_db(path)
    db.adopt_legacy(111, "Europe/Moscow")
    db.adopt_legacy(111, "Europe/Moscow")  # повторный запуск ничего не ломает

    t = tutor_by_tg(111)
    assert t["evening_time"] == "20:30" and t["morning_sent"] == "2026-12-08"
    st = db.q1("SELECT * FROM students WHERE id = 1")
    assert st["tutor_id"] == t["id"]
    assert st["chat_id"] is None  # репетитор был привязан к своему ученику — отвязан
    assert db.q1("SELECT tutor_id FROM lessons WHERE id = 1")["tutor_id"] == t["id"]
    assert db.q1("SELECT COUNT(*) AS c FROM tutors")["c"] == 1

    h.msg(111, BTN_STUDENTS)
    assert "Илина" in keyboard_texts(h.last_markup(111))
