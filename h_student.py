"""Раздел ученика: ближайшие занятия у всех его репетиторов."""
from __future__ import annotations

from collections import Counter

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.types import Message

from db import q
from logic import ensure_lessons, get_tutor
from tg import BTN_MY, STUDENT_MENU, TUTOR_MENU
from util import FMT, esc, fdate, flesson_time, now, reset_tz, to_dt, use_tz

router = Router(name="student")


@router.message(F.text == BTN_MY)
@router.message(Command("my"))
async def student_my(m: Message, tutor=None):
    rows = q("""SELECT st.* FROM students st JOIN tutors t ON t.id = st.tutor_id
                WHERE st.chat_id = ? AND st.archived = 0 ORDER BY t.name, st.name""", m.from_user.id)
    if not rows:
        if tutor:
            # У репетитора могла остаться клавиатура ученика.
            return await m.answer("Вы преподаватель — вот ваше меню 👇", reply_markup=TUTOR_MENU)
        return await m.answer("Вы не подключены к расписанию. Попросите у преподавателя ссылку-приглашение.")

    per_tutor = Counter(r["tutor_id"] for r in rows)
    parts = []
    for st in rows:
        t = get_tutor(st["tutor_id"])
        token = use_tz(t["tz"])  # время занятий — в часовом поясе этого репетитора
        try:
            ensure_lessons(t)
            lessons = q("""SELECT * FROM lessons WHERE student_id = ? AND status = 'planned' AND start > ?
                           ORDER BY start LIMIT 10""", st["id"], now().strftime(FMT))
        finally:
            reset_tz(token)
        head = f"📅 <b>Ближайшие занятия у {esc(t['name'])}</b>"
        if per_tutor[st["tutor_id"]] > 1:
            head += f" — {esc(st['name'])}"
        if lessons:
            body = "\n".join(f"• {fdate(to_dt(r['start'])).capitalize()}, {flesson_time(r['start'], r['duration'])}"
                             for r in lessons)
        else:
            body = "Запланированных занятий пока нет."
        parts.append(f"{head}\n\n{body}")
    await m.answer("\n\n".join(parts) + "\n\n<i>В день занятия напомню утром и за час до начала.</i>",
                   reply_markup=TUTOR_MENU if tutor else STUDENT_MENU)


@router.message()
async def fallback(m: Message, tutor=None):
    if tutor:
        await m.answer("Выберите действие в меню ниже 👇", reply_markup=TUTOR_MENU)
    elif q("SELECT 1 FROM students WHERE chat_id = ? AND archived = 0", m.from_user.id):
        await m.answer(f"Я умею показывать расписание — кнопка «{BTN_MY}». "
                       "По остальным вопросам напишите преподавателю напрямую.", reply_markup=STUDENT_MENU)
    else:
        await m.answer("Чтобы подключиться, перейдите по ссылке-приглашению от вашего преподавателя. "
                       "Если вы репетитор — нажмите /start.")
