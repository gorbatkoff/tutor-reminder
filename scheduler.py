"""Фоновые задачи: каждые 30 секунд для каждого репетитора в его часовом поясе."""
from __future__ import annotations

import asyncio
import logging
from datetime import timedelta

import tg
from config import MONTHLY_REPORT_HOUR, MORNING_REMINDER, REMIND_BEFORE_MIN, SEND_PAUSE
from db import ex, q, q1
from h_tutor import evening_view, send_stats
from logic import ensure_lessons, signed, update_tutor
from tg import kb, btn
from util import FMT, esc, flesson_time, lessons_word, money, now, plural, reset_tz, to_dt, use_tz

log = logging.getLogger("tutor-bot")


async def send_reminders(t):
    """За час до занятия — напоминание ученику."""
    n = now()
    rows = q("""SELECT l.*, st.chat_id FROM lessons l JOIN students st ON st.id = l.student_id
                WHERE l.tutor_id = ? AND st.archived = 0 AND l.status = 'planned' AND l.reminded = 0
                  AND l.start > ? AND l.start <= ?""",
             t["id"], n.strftime(FMT), (n + timedelta(minutes=REMIND_BEFORE_MIN)).strftime(FMT))
    for r in rows:
        ex("UPDATE lessons SET reminded = 1 WHERE id = ?", r["id"])
        if not r["chat_id"]:
            continue
        mins = int((to_dt(r["start"]) - n).total_seconds() // 60)
        when = "через час" if mins >= REMIND_BEFORE_MIN - 5 else f"через {mins} {plural(mins, 'минуту', 'минуты', 'минут')}"
        text = f"🔔 Напоминание: {when} занятие — сегодня в <b>{to_dt(r['start']):%H:%M}</b>."
        await tg.safe_send(r["chat_id"], signed(t, text), reply_markup=tg.menu_for(r["chat_id"]))
        await asyncio.sleep(SEND_PAUSE)


async def send_morning(t):
    """В 9:00 — репетитору сводка на день, ученикам список сегодняшних занятий.

    Занятия, до которых меньше часа (т.е. раньше ~10:00), ученикам не дублируем:
    по ним и так придёт напоминание за час.
    """
    n = now()
    today = n.date().isoformat()
    if n.strftime("%H:%M") < MORNING_REMINDER or n.hour >= 12 or t["morning_sent"] == today:
        return
    update_tutor(t["id"], morning_sent=today)

    day = q("""SELECT l.*, st.name FROM lessons l JOIN students st ON st.id = l.student_id
               WHERE l.tutor_id = ? AND l.status = 'planned' AND substr(l.start, 1, 10) = ? ORDER BY l.start""",
            t["id"], today)
    if day:
        lines = [f"☀️ <b>Доброе утро! Сегодня {lessons_word(len(day))}</b>\n"]
        lines += [f"• {flesson_time(r['start'], r['duration'])} — {esc(r['name'])}" for r in day]
        lines.append(f"\n💰 Итого за день: {money(sum(r['price'] for r in day))}")
        await tg.safe_send(t["tg_id"], "\n".join(lines), reply_markup=kb([btn("📅 Открыть расписание", "sch:0")]))

    rows = q("""SELECT l.*, st.chat_id FROM lessons l JOIN students st ON st.id = l.student_id
                WHERE l.tutor_id = ? AND l.status = 'planned' AND st.chat_id IS NOT NULL AND st.archived = 0
                  AND substr(l.start, 1, 10) = ? AND l.start > ? ORDER BY l.start""",
             t["id"], today, (n + timedelta(minutes=REMIND_BEFORE_MIN)).strftime(FMT))
    by_chat: dict[int, list] = {}
    for r in rows:
        by_chat.setdefault(r["chat_id"], []).append(r)
    for chat_id, lessons in by_chat.items():
        if len(lessons) == 1:
            text = f"☀️ Доброе утро! Сегодня занятие в <b>{to_dt(lessons[0]['start']):%H:%M}</b>."
        else:
            times = ", ".join(f"<b>{to_dt(r['start']):%H:%M}</b>" for r in lessons)
            text = f"☀️ Доброе утро! Сегодня занятия в {times}."
        await tg.safe_send(chat_id, signed(t, text + "\nЗа час до начала напомню ещё раз."),
                           reply_markup=tg.menu_for(chat_id))
        await asyncio.sleep(SEND_PAUSE)


async def send_evening(t):
    n = now()
    today = n.date().isoformat()
    if n.strftime("%H:%M") < t["evening_time"] or t["evening_sent"] == today:
        return
    update_tutor(t["id"], evening_sent=today)
    if not q1("SELECT 1 FROM lessons WHERE tutor_id = ? AND substr(start, 1, 10) = ?", t["id"], today):
        return
    text, markup = evening_view(t, today)
    await tg.safe_send(t["tg_id"], text, reply_markup=markup)


async def send_monthly(t):
    n = now()
    key = f"{n.year}-{n.month}"
    if n.day != 1 or n.hour < MONTHLY_REPORT_HOUR or t["monthly_sent"] == key:
        return
    update_tutor(t["id"], monthly_sent=key)
    y, m = (n.year, n.month - 1) if n.month > 1 else (n.year - 1, 12)
    await send_stats(t, t["tg_id"], y, m, nav=True, header="🗓 Месяц закончился — вот итоги.")


async def run_for_tutor(t):
    token = use_tz(t["tz"])
    try:
        for job in (ensure_lessons, send_morning, send_reminders, send_evening, send_monthly):
            try:
                res = job(t)
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                log.exception("Ошибка в фоновой задаче %s (репетитор %s)", job.__name__, t["id"])
    finally:
        reset_tz(token)


async def tick():
    for t in q("SELECT * FROM tutors WHERE blocked = 0"):
        await run_for_tutor(t)


async def scheduler():
    while True:
        try:
            await tick()
        except Exception:
            log.exception("Ошибка планировщика")
        await asyncio.sleep(30)
