"""Данные репетитора: доступ только к своим записям, расписание, статистика."""
from __future__ import annotations

import secrets
from datetime import date, timedelta

import db
import tg
from config import HORIZON_DAYS
from db import ex, q, q1
from util import (MONTHS_NOM, MONTHS_PREP, WD_SHORT, esc, flesson_time, lessons_word, money, now,
                  status_icon, to_dt)


# ───────────────────────── репетиторы ─────────────────────────
TUTOR_FIELDS = {"name", "tz", "evening_time", "morning_sent", "evening_sent", "monthly_sent"}


def tutor_by_tg(tg_id: int):
    return q1("SELECT * FROM tutors WHERE tg_id = ?", tg_id)


def get_tutor(tid: int):
    return q1("SELECT * FROM tutors WHERE id = ?", tid)


def update_tutor(tid: int, **fields):
    for k, v in fields.items():
        if k not in TUTOR_FIELDS:
            raise ValueError(k)
        ex(f"UPDATE tutors SET {k} = ? WHERE id = ?", v, tid)


# ───────────────────────── доступ только к своим данным ─────────────────────────
# Номера в кнопках можно подделать, поэтому каждая запись по номеру
# достаётся только вместе с проверкой, что она принадлежит этому репетитору.
def own_student(tutor, sid: int):
    return q1("SELECT * FROM students WHERE id = ? AND tutor_id = ? AND archived = 0", sid, tutor["id"])


def own_lesson(tutor, lid: int):
    return q1("""SELECT l.*, st.name, st.chat_id FROM lessons l JOIN students st ON st.id = l.student_id
                 WHERE l.id = ? AND l.tutor_id = ?""", lid, tutor["id"])


def own_slot(tutor, slot_id: int):
    return q1("""SELECT sl.* FROM slots sl JOIN students st ON st.id = sl.student_id
                 WHERE sl.id = ? AND st.tutor_id = ?""", slot_id, tutor["id"])


# ───────────────────────── расписание ─────────────────────────
def ensure_lessons(tutor):
    """Создаёт занятия из постоянного расписания репетитора на HORIZON_DAYS вперёд."""
    today = now().date()
    slots = q("""SELECT sl.*, st.price, st.duration FROM slots sl
                 JOIN students st ON st.id = sl.student_id WHERE st.archived = 0 AND st.tutor_id = ?""", tutor["id"])
    for sl in slots:
        for i in range(HORIZON_DAYS):
            d = today + timedelta(days=i)
            if d.weekday() != sl["weekday"] or d.isoformat() < sl["since"]:
                continue
            cur = db.conn.execute("INSERT OR IGNORE INTO slot_gen(slot_id, day) VALUES(?, ?)", (sl["id"], d.isoformat()))
            if cur.rowcount:
                db.conn.execute(
                    "INSERT INTO lessons(tutor_id, student_id, start, duration, price, slot_id) VALUES(?, ?, ?, ?, ?, ?)",
                    (tutor["id"], sl["student_id"], f"{d.isoformat()} {sl['tm']}", sl["duration"], sl["price"], sl["id"]),
                )
    db.conn.commit()


def new_code() -> str:
    return secrets.token_urlsafe(8).replace("-", "x").replace("_", "y")


def conflicts(tutor, start: str, duration: int, exclude_id: int = 0):
    """Занятия репетитора, пересекающиеся по времени с указанным интервалом."""
    s = to_dt(start)
    e = s + timedelta(minutes=duration)
    res = []
    for r in q("""SELECT l.*, st.name FROM lessons l JOIN students st ON st.id = l.student_id
                  WHERE l.tutor_id = ? AND substr(l.start, 1, 10) = ? AND l.status = 'planned' AND l.id != ?""",
               tutor["id"], start[:10], exclude_id):
        rs = to_dt(r["start"])
        if rs < e and s < rs + timedelta(minutes=r["duration"]):
            res.append(r)
    return res


def conflict_warning(tutor, start: str, duration: int, lid: int) -> str:
    c = conflicts(tutor, start, duration, lid)
    if not c:
        return ""
    names = ", ".join(f"{esc(r['name'])} ({flesson_time(r['start'], r['duration'])})" for r in c)
    return f"\n⚠️ В это время уже есть занятие: {names}."


# ───────────────────────── статистика ─────────────────────────
def month_bounds(y: int, m: int):
    return date(y, m, 1), date(y + (m == 12), m % 12 + 1, 1)


def build_stats(tutor, y: int, m: int) -> list[str]:
    """Статистика репетитора за месяц. Возвращает список сообщений (с учётом лимита Telegram)."""
    start, end = month_bounds(y, m)
    rows = q("""SELECT l.*, st.name FROM lessons l JOIN students st ON st.id = l.student_id
                WHERE l.tutor_id = ? AND l.start >= ? AND l.start < ? ORDER BY st.name COLLATE NOCASE, l.start""",
             tutor["id"], start.isoformat(), end.isoformat())
    n = now()
    title = f"📊 <b>Статистика за {MONTHS_NOM[m - 1]} {y}</b>"
    if not rows:
        return [f"{title}\n\nВ {MONTHS_PREP[m - 1]} занятий не было."]

    by_student: dict[int, list] = {}
    for r in rows:
        by_student.setdefault(r["student_id"], []).append(r)

    tot_done = tot_sum = tot_missed = tot_future = tot_future_sum = 0
    blocks = []
    for lessons in by_student.values():
        done = [r for r in lessons if r["status"] == "planned" and to_dt(r["start"]) <= n]
        future = [r for r in lessons if r["status"] == "planned" and to_dt(r["start"]) > n]
        missed = [r for r in lessons if r["status"] == "cancelled"]
        s = sum(r["price"] for r in done)
        tot_done += len(done)
        tot_sum += s
        tot_missed += len(missed)
        tot_future += len(future)
        tot_future_sum += sum(r["price"] for r in future)

        head = f"👤 <b>{esc(lessons[0]['name'])}</b> — {lessons_word(len(done))}, {money(s)}"
        extra = []
        if missed:
            extra.append(f"не было: {len(missed)}")
        if future:
            extra.append(f"впереди: {len(future)}")
        if extra:
            head += f"\n<i>{', '.join(extra)}</i>"
        lines = []
        for r in lessons:
            d = to_dt(r["start"])
            line = f"{status_icon(r)} {WD_SHORT[d.weekday()]} {d:%d.%m} · {flesson_time(r['start'], r['duration'])} · {money(r['price'])}"
            if r["status"] == "cancelled":
                line = f"❌ <s>{WD_SHORT[d.weekday()]} {d:%d.%m} · {d:%H:%M}</s> — не было"
            lines.append(line)
        blocks.append(f"{head}\n<blockquote expandable>" + "\n".join(lines) + "</blockquote>")

    summary = [title, "", f"✅ Проведено: <b>{lessons_word(tot_done)}</b>", f"💰 Заработано: <b>{money(tot_sum)}</b>"]
    if tot_missed:
        summary.append(f"❌ Не было: {lessons_word(tot_missed)}")
    if tot_future:
        summary.append(f"🕒 Ещё запланировано: {lessons_word(tot_future)} на {money(tot_future_sum)}")
    summary.append(f"👥 Учеников: {len(by_student)}")
    summary.append("\nПодробности по каждому ученику — нажмите на цитату, чтобы развернуть.")

    messages, cur = [], "\n".join(summary)
    for b in blocks:
        if len(cur) + len(b) + 2 > 3900:
            messages.append(cur)
            cur = b
        else:
            cur += "\n\n" + b
    messages.append(cur)
    return messages


# ───────────────────────── сообщения ученикам ─────────────────────────
def signed(tutor, text: str) -> str:
    """Ученик может заниматься у нескольких репетиторов — подписываем, от кого сообщение."""
    return f"🧑‍🏫 <b>{esc(tutor['name'])}</b>\n{text}"


async def notify_student(tutor, lesson_id: int, text: str):
    l = own_lesson(tutor, lesson_id)
    if l and l["chat_id"]:
        await tg.safe_send(l["chat_id"], signed(tutor, text), reply_markup=tg.menu_for(l["chat_id"]))
