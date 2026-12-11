"""Меню и действия репетитора.

Каждый обработчик получает `tutor` — запись репетитора, который пишет боту (её кладёт
middleware в main.py). Всё, что достаётся по номеру из кнопки или из состояния диалога,
проверяется через own_student / own_lesson / own_slot: чужие записи недоступны.
"""
from __future__ import annotations

from datetime import date, timedelta

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from config import MONTHLY_REPORT_HOUR, MORNING_REMINDER, REMIND_BEFORE_MIN, TZ_NAMES, tz_label
from db import ex, q
from logic import (build_stats, conflict_warning, ensure_lessons, get_tutor, new_code, notify_student,
                   own_lesson, own_slot, own_student, update_tutor)
from tg import (BTN_ADD, BTN_SCHEDULE, BTN_SETTINGS, BTN_STATS, BTN_STUDENTS, CANCEL_KB, btn, dates_kb, edit,
                invite_link, kb, send, tz_kb)
from util import (FMT, MONTHS_GEN, MONTHS_NOM, WD_CAP, WD_PLURAL, esc, fdate, flesson_time, lessons_word, money,
                  now, parse_date, parse_int, parse_time, status_icon, status_text, to_dt)


def is_tutor(_, tutor=None) -> bool:
    return tutor is not None


router = Router(name="tutor")
router.message.filter(is_tutor)
router.callback_query.filter(is_tutor)


class NewStudent(StatesGroup):
    name = State()
    price = State()
    duration = State()


class EditStudent(StatesGroup):
    value = State()


class SlotAdd(StatesGroup):
    weekday = State()
    time = State()


class LessonFlow(StatesGroup):
    student = State()
    date = State()
    time = State()


class LessonPrice(StatesGroup):
    value = State()


class EveningTime(StatesGroup):
    value = State()


class TutorName(StatesGroup):
    value = State()


NOT_FOUND_LESSON = "Занятие не найдено — возможно, оно удалено."


# ───────────────────────── меню ─────────────────────────
@router.message(F.text == BTN_SCHEDULE)
async def menu_schedule(m: Message, state: FSMContext, tutor):
    await state.clear()
    text, markup = schedule_view(tutor, 0)
    await m.answer(text, reply_markup=markup)


@router.message(F.text == BTN_STUDENTS)
async def menu_students(m: Message, state: FSMContext, tutor):
    await state.clear()
    text, markup = students_view(tutor)
    await m.answer(text, reply_markup=markup)


@router.message(F.text == BTN_ADD)
async def menu_add(m: Message, state: FSMContext, tutor):
    await state.clear()
    students = q("SELECT * FROM students WHERE tutor_id = ? AND archived = 0 ORDER BY name COLLATE NOCASE", tutor["id"])
    if not students:
        await m.answer("Сначала добавьте ученика.", reply_markup=kb([btn("➕ Новый ученик", "stnew")]))
        return
    rows = [[btn(s["name"], f"al:{s['id']}")] for s in students]
    rows.append([btn("✖️ Отмена", "cancel")])
    await m.answer("<b>Новое занятие</b>\n\nДля какого ученика?", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@router.message(F.text == BTN_STATS)
async def menu_stats(m: Message, state: FSMContext, tutor):
    await state.clear()
    n = now()
    await send_stats(tutor, m.chat.id, n.year, n.month, nav=True)


@router.message(F.text == BTN_SETTINGS)
async def menu_settings(m: Message, state: FSMContext, tutor):
    await state.clear()
    text, markup = settings_view(tutor)
    await m.answer(text, reply_markup=markup)


@router.callback_query(F.data == "cancel")
async def cb_cancel(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await edit(cb, "Действие отменено.")


@router.callback_query(F.data == "noop")
async def cb_noop(cb: CallbackQuery):
    await cb.answer()


# ───────────────────────── расписание ─────────────────────────
def schedule_view(tutor, offset: int):
    ensure_lessons(tutor)
    start = now().date() + timedelta(days=7 * offset)
    end = start + timedelta(days=7)
    rows = q("""SELECT l.*, st.name FROM lessons l JOIN students st ON st.id = l.student_id
                WHERE l.tutor_id = ? AND l.start >= ? AND l.start < ? ORDER BY l.start""",
             tutor["id"], start.isoformat(), end.isoformat())
    last = end - timedelta(days=1)
    period = f"{start.day} {MONTHS_GEN[start.month - 1]} — {last.day} {MONTHS_GEN[last.month - 1]}"
    lines = [f"📅 <b>Расписание: {period}</b>"]
    if not rows:
        lines.append("\nЗанятий нет.")
    current_day = None
    buttons = []
    for r in rows:
        d = to_dt(r["start"])
        if d.date() != current_day:
            current_day = d.date()
            today_mark = " · сегодня" if current_day == now().date() else ""
            lines.append(f"\n<b>{fdate(current_day).capitalize()}</b>{today_mark}")
        name = esc(r["name"])
        t = flesson_time(r["start"], r["duration"])
        lines.append(f"{status_icon(r)} {t} — <s>{name}</s>" if r["status"] == "cancelled" else f"{status_icon(r)} {t} — {name}")
        buttons.append([btn(f"{status_icon(r)} {WD_CAP[d.weekday()]} {d:%d.%m} {d:%H:%M} · {r['name']}", f"les:{r['id']}")])
    if rows:
        lines.append("\nНажмите на занятие, чтобы перенести, отменить или изменить цену.")
    buttons.append([btn("◀️", f"sch:{offset - 1}"), btn("Сегодня", "sch:0"), btn("▶️", f"sch:{offset + 1}")])
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@router.callback_query(F.data.startswith("sch:"))
async def cb_schedule(cb: CallbackQuery, state: FSMContext, tutor):
    await state.clear()
    text, markup = schedule_view(tutor, int(cb.data[4:]))
    await edit(cb, text, markup)


def lesson_view(tutor, lid: int):
    l = own_lesson(tutor, lid)
    if not l:
        return NOT_FOUND_LESSON, None
    d = to_dt(l["start"])
    past = d <= now()
    text = (f"<b>{esc(l['name'])}</b>\n"
            f"🗓 {fdate(d).capitalize()}, {flesson_time(l['start'], l['duration'])}\n"
            f"💰 {money(l['price'])}\n"
            f"{status_text(l)}")
    if l["slot_id"]:
        text += "\n<i>Из постоянного расписания</i>"
    toggle = ("↩️ Вернуть — занятие было" if past else "↩️ Вернуть в расписание") if l["status"] == "cancelled" \
        else ("❌ Не было" if past else "❌ Отменить")
    markup = kb([btn(toggle, f"lx:{lid}")],
                [btn("🔁 Перенести", f"lmv:{lid}"), btn("💰 Цена", f"lpr:{lid}")],
                [btn("🗑 Удалить", f"ldel:{lid}"), btn("◀️ К расписанию", "sch:0")])
    return text, markup


@router.callback_query(F.data.startswith("les:"))
async def cb_lesson(cb: CallbackQuery, state: FSMContext, tutor):
    await state.clear()
    text, markup = lesson_view(tutor, int(cb.data[4:]))
    await edit(cb, text, markup)


@router.callback_query(F.data.startswith("lx:"))
async def cb_lesson_toggle(cb: CallbackQuery, tutor):
    lid = int(cb.data[3:])
    l = own_lesson(tutor, lid)
    if not l:
        return await cb.answer(NOT_FOUND_LESSON, show_alert=True)
    new = "planned" if l["status"] == "cancelled" else "cancelled"
    ex("UPDATE lessons SET status = ? WHERE id = ? AND tutor_id = ?", new, lid, tutor["id"])
    d = to_dt(l["start"])
    if d > now():
        when = f"{fdate(d)}, {d:%H:%M}"
        if new == "cancelled":
            await notify_student(tutor, lid, f"❌ Занятие <b>{when}</b> отменено.")
        else:
            await notify_student(tutor, lid, f"✅ Занятие <b>{when}</b> снова в расписании.")
    text, markup = lesson_view(tutor, lid)
    await edit(cb, text, markup)


@router.callback_query(F.data.startswith("ldel:"))
async def cb_lesson_del(cb: CallbackQuery, tutor):
    lid = int(cb.data[5:])
    l = own_lesson(tutor, lid)
    if not l:
        return await cb.answer(NOT_FOUND_LESSON, show_alert=True)
    hint = ""
    if l["slot_id"]:
        hint = "\n\nЭто занятие из постоянного расписания — удалится только эта дата, остальные недели останутся."
    d = to_dt(l["start"])
    await edit(cb, f"Удалить занятие <b>{esc(l['name'])}</b>, {fdate(d)} в {d:%H:%M}?\n"
                   f"Оно пропадёт из расписания и статистики. Если занятие просто не состоялось, лучше отметить «Не было».{hint}",
               kb([btn("🗑 Да, удалить", f"ldel!:{lid}"), btn("Назад", f"les:{lid}")]))


@router.callback_query(F.data.startswith("ldel!:"))
async def cb_lesson_del_ok(cb: CallbackQuery, tutor):
    lid = int(cb.data[6:])
    l = own_lesson(tutor, lid)
    if not l:
        return await cb.answer(NOT_FOUND_LESSON, show_alert=True)
    if l["status"] == "planned" and to_dt(l["start"]) > now():
        d = to_dt(l["start"])
        await notify_student(tutor, lid, f"❌ Занятие <b>{fdate(d)}, {d:%H:%M}</b> отменено.")
    ex("DELETE FROM lessons WHERE id = ? AND tutor_id = ?", lid, tutor["id"])
    text, markup = schedule_view(tutor, 0)
    await edit(cb, "🗑 Занятие удалено.\n\n" + text, markup)


@router.callback_query(F.data.startswith("lpr:"))
async def cb_lesson_price(cb: CallbackQuery, state: FSMContext, tutor):
    lid = int(cb.data[4:])
    if not own_lesson(tutor, lid):
        return await cb.answer(NOT_FOUND_LESSON, show_alert=True)
    await state.set_state(LessonPrice.value)
    await state.update_data(lesson_id=lid)
    await edit(cb, "Введите цену этого занятия в рублях, например <code>1500</code>.\n"
                   "<i>Изменится только это занятие. Цену для всех занятий ученика меняют в его карточке.</i>",
               kb([btn("✖️ Отмена", f"les:{lid}")]))


@router.message(LessonPrice.value)
async def st_lesson_price(m: Message, state: FSMContext, tutor):
    price = parse_int(m.text)
    if price is None:
        return await m.answer("Нужно число, например <code>1500</code>.")
    lid = (await state.get_data())["lesson_id"]
    await state.clear()
    if not own_lesson(tutor, lid):
        return await m.answer(NOT_FOUND_LESSON)
    ex("UPDATE lessons SET price = ? WHERE id = ? AND tutor_id = ?", price, lid, tutor["id"])
    text, markup = lesson_view(tutor, lid)
    await m.answer("✅ Цена изменена.\n\n" + text, reply_markup=markup)


@router.callback_query(F.data.startswith("lmv:"))
async def cb_lesson_move(cb: CallbackQuery, state: FSMContext, tutor):
    lid = int(cb.data[4:])
    l = own_lesson(tutor, lid)
    if not l:
        return await cb.answer(NOT_FOUND_LESSON, show_alert=True)
    await state.set_state(LessonFlow.date)
    await state.update_data(mode="move", lesson_id=lid, student_id=l["student_id"])
    d = to_dt(l["start"])
    await edit(cb, f"<b>Перенос занятия</b> — {esc(l['name'])}, {fdate(d)} в {d:%H:%M}\n\n"
                   "Выберите новую дату или напишите её, например <code>15.12</code>.",
               dates_kb(f"les:{lid}"))


# ───────────────────────── добавление занятия ─────────────────────────
@router.callback_query(F.data.startswith("al:"))
async def cb_add_lesson_student(cb: CallbackQuery, state: FSMContext, tutor):
    sid = int(cb.data[3:])
    st = own_student(tutor, sid)
    if not st:
        return await cb.answer("Ученик удалён", show_alert=True)
    await state.set_state(LessonFlow.date)
    await state.update_data(mode="add", student_id=sid)
    await edit(cb, f"<b>Новое занятие</b> — {esc(st['name'])}\n\n"
                   "Выберите дату или напишите её, например <code>15.12</code>. "
                   "Можно указать и прошедшую дату, если забыли внести занятие.",
               dates_kb("cancel"))


async def ask_time(target: Message, state: FSMContext, d: date, edit_cb: CallbackQuery | None = None):
    await state.update_data(date=d.isoformat())
    await state.set_state(LessonFlow.time)
    text = f"🗓 {fdate(d).capitalize()}\n\nВо сколько? Напишите время, например <code>18:30</code>."
    if edit_cb:
        await edit(edit_cb, text, CANCEL_KB)
    else:
        await target.answer(text, reply_markup=CANCEL_KB)


@router.callback_query(LessonFlow.date, F.data.startswith("d:"))
async def cb_pick_date(cb: CallbackQuery, state: FSMContext):
    await ask_time(cb.message, state, date.fromisoformat(cb.data[2:]), cb)


@router.message(LessonFlow.date)
async def st_pick_date(m: Message, state: FSMContext):
    d = parse_date(m.text)
    if not d:
        return await m.answer("Не понял дату. Напишите в формате <code>15.12</code> или выберите кнопкой выше.")
    await ask_time(m, state, d)


@router.message(LessonFlow.time)
async def st_pick_time(m: Message, state: FSMContext, tutor):
    tm = parse_time(m.text)
    if not tm:
        return await m.answer("Не понял время. Напишите, например, <code>18:30</code>.")
    data = await state.get_data()
    await state.clear()
    start = f"{data['date']} {tm}"
    d = to_dt(start)
    when = f"{fdate(d)}, {d:%H:%M}"

    if data["mode"] == "move":
        lid = data["lesson_id"]
        old = own_lesson(tutor, lid)
        if not old:
            return await m.answer(NOT_FOUND_LESSON)
        old_d = to_dt(old["start"])
        ex("UPDATE lessons SET start = ?, status = 'planned', reminded = 0 WHERE id = ? AND tutor_id = ?",
           start, lid, tutor["id"])
        if d > now() or old_d > now():
            await notify_student(tutor, lid,
                                 f"🔁 Занятие перенесено\nбыло: <s>{fdate(old_d)}, {old_d:%H:%M}</s>\nстало: <b>{when}</b>")
        warn = conflict_warning(tutor, start, old["duration"], lid)
        text, markup = lesson_view(tutor, lid)
        return await m.answer(f"✅ Перенесено на {when}.{warn}\n\n{text}", reply_markup=markup)

    st = own_student(tutor, data["student_id"])
    if not st:
        return await m.answer("Ученик удалён — занятие не добавлено.")
    lid = ex("INSERT INTO lessons(tutor_id, student_id, start, duration, price) VALUES(?, ?, ?, ?, ?)",
             tutor["id"], st["id"], start, st["duration"], st["price"])
    if d > now():
        await notify_student(tutor, lid, f"🗓 Новое занятие: <b>{when}</b>")
    warn = conflict_warning(tutor, start, st["duration"], lid)
    text, markup = lesson_view(tutor, lid)
    await m.answer(f"✅ Занятие добавлено.{warn}\n\n{text}", reply_markup=markup)


# ───────────────────────── ученики ─────────────────────────
def students_view(tutor):
    students = q("SELECT * FROM students WHERE tutor_id = ? AND archived = 0 ORDER BY name COLLATE NOCASE", tutor["id"])
    if not students:
        text = "👥 <b>Ученики</b>\n\nПока никого нет. Добавьте первого ученика — я выдам ссылку-приглашение для него."
    else:
        text = f"👥 <b>Ученики</b> ({len(students)})\n\n🔗 — подключён к боту и получает напоминания"
    rows = [[btn(("🔗 " if s["chat_id"] else "") + f"{s['name']} · {money(s['price'])}", f"st:{s['id']}")] for s in students]
    rows.append([btn("➕ Новый ученик", "stnew")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def student_view(tutor, sid: int):
    st = own_student(tutor, sid)
    if not st:
        return "Ученик не найден.", None
    ensure_lessons(tutor)
    slots = q("SELECT * FROM slots WHERE student_id = ? ORDER BY weekday, tm", sid)
    upcoming = q("""SELECT * FROM lessons WHERE student_id = ? AND tutor_id = ? AND status = 'planned' AND start > ?
                    ORDER BY start LIMIT 3""", sid, tutor["id"], now().strftime(FMT))
    lines = [f"👤 <b>{esc(st['name'])}</b>",
             f"💰 {money(st['price'])} за занятие · ⏱ {st['duration']} мин",
             "🔗 Подключён к боту" if st["chat_id"] else "⚪️ Ещё не перешёл по ссылке — напоминания не приходят"]
    if slots:
        lines.append("\n<b>Постоянное расписание:</b>")
        lines += [f"• по {WD_PLURAL[s['weekday']]} в {s['tm']}" for s in slots]
    if upcoming:
        lines.append("\n<b>Ближайшие занятия:</b>")
        lines += [f"• {fdate(to_dt(l['start']))}, {to_dt(l['start']):%H:%M}" for l in upcoming]
    markup = kb([btn("🗓 Постоянное расписание", f"sts:{sid}")],
                [btn("➕ Разовое занятие", f"al:{sid}")],
                [btn("💰 Цена", f"se:{sid}:price"), btn("⏱ Длительность", f"se:{sid}:duration"), btn("✏️ Имя", f"se:{sid}:name")],
                [btn("🔗 Ссылка-приглашение", f"sinv:{sid}")],
                [btn("🗑 Удалить ученика", f"sdel:{sid}"), btn("◀️ Все ученики", "stl")])
    return "\n".join(lines), markup


@router.callback_query(F.data == "stl")
async def cb_students(cb: CallbackQuery, state: FSMContext, tutor):
    await state.clear()
    text, markup = students_view(tutor)
    await edit(cb, text, markup)


@router.callback_query(F.data.startswith("st:"))
async def cb_student(cb: CallbackQuery, state: FSMContext, tutor):
    await state.clear()
    text, markup = student_view(tutor, int(cb.data[3:]))
    await edit(cb, text, markup)


@router.callback_query(F.data == "stnew")
async def cb_new_student(cb: CallbackQuery, state: FSMContext):
    await state.set_state(NewStudent.name)
    await edit(cb, "<b>Новый ученик</b> · шаг 1 из 3\n\nКак зовут ученика? Это имя увидите вы, и с ним бот будет обращаться к ученику.",
               CANCEL_KB)


@router.message(NewStudent.name)
async def st_new_name(m: Message, state: FSMContext):
    name = (m.text or "").strip()
    if not name or len(name) > 60:
        return await m.answer("Напишите имя текстом (до 60 символов).")
    await state.update_data(name=name)
    await state.set_state(NewStudent.price)
    await m.answer(f"<b>{esc(name)}</b> · шаг 2 из 3\n\nСколько стоит одно занятие? Напишите сумму в рублях, например <code>1500</code>.",
                   reply_markup=CANCEL_KB)


@router.message(NewStudent.price)
async def st_new_price(m: Message, state: FSMContext):
    price = parse_int(m.text)
    if price is None:
        return await m.answer("Нужно число, например <code>1500</code>.")
    await state.update_data(price=price)
    await state.set_state(NewStudent.duration)
    await m.answer("Шаг 3 из 3\n\nСколько длится занятие? Выберите или напишите число минут.",
                   reply_markup=kb([btn("40 мин", "dur:40"), btn("45 мин", "dur:45"), btn("60 мин", "dur:60")],
                                   [btn("✖️ Отмена", "cancel")]))


async def finish_new_student(target: Message, state: FSMContext, tutor, duration: int):
    data = await state.get_data()
    await state.clear()
    code = new_code()
    sid = ex("INSERT INTO students(tutor_id, name, price, duration, code) VALUES(?, ?, ?, ?, ?)",
             tutor["id"], data["name"], data["price"], duration, code)
    link = await invite_link(code)
    await target.answer(
        f"✅ Ученик <b>{esc(data['name'])}</b> добавлен.\n\n"
        f"Перешлите ему эту ссылку:\n{link}\n\n"
        "После перехода он закрепится за вами и будет получать напоминания за час до занятия.\n\n"
        "Теперь добавьте постоянное расписание — и занятия будут появляться автоматически каждую неделю.",
        reply_markup=kb([btn("🗓 Добавить постоянное расписание", f"ssa:{sid}")],
                        [btn("👤 Карточка ученика", f"st:{sid}")]),
        disable_web_page_preview=True)


@router.callback_query(NewStudent.duration, F.data.startswith("dur:"))
async def cb_new_duration(cb: CallbackQuery, state: FSMContext, tutor):
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    await finish_new_student(cb.message, state, tutor, int(cb.data[4:]))


@router.message(NewStudent.duration)
async def st_new_duration(m: Message, state: FSMContext, tutor):
    dur = parse_int(m.text)
    if not dur or dur > 600:
        return await m.answer("Напишите длительность в минутах, например <code>60</code>.")
    await finish_new_student(m, state, tutor, dur)


FIELD_PROMPTS = {
    "name": "Напишите новое имя ученика.",
    "price": "Напишите новую цену занятия в рублях, например <code>1500</code>.\n"
             "<i>Она применится ко всем будущим занятиям. Прошедшие останутся по старой цене.</i>",
    "duration": "Напишите длительность занятия в минутах, например <code>60</code>.\n"
                "<i>Применится ко всем будущим занятиям.</i>",
}


@router.callback_query(F.data.startswith("se:"))
async def cb_edit_student(cb: CallbackQuery, state: FSMContext, tutor):
    _, sid, field = cb.data.split(":")
    if field not in FIELD_PROMPTS or not own_student(tutor, int(sid)):
        return await cb.answer("Ученик удалён", show_alert=True)
    await state.set_state(EditStudent.value)
    await state.update_data(student_id=int(sid), field=field)
    await edit(cb, FIELD_PROMPTS[field], kb([btn("✖️ Отмена", f"st:{sid}")]))


@router.message(EditStudent.value)
async def st_edit_student(m: Message, state: FSMContext, tutor):
    data = await state.get_data()
    sid, field = data["student_id"], data["field"]
    if not own_student(tutor, sid):
        await state.clear()
        return await m.answer("Ученик не найден.")
    if field == "name":
        val = (m.text or "").strip()
        if not val or len(val) > 60:
            return await m.answer("Напишите имя текстом (до 60 символов).")
        ex("UPDATE students SET name = ? WHERE id = ? AND tutor_id = ?", val, sid, tutor["id"])
    else:
        val = parse_int(m.text)
        if not val or (field == "duration" and val > 600):
            return await m.answer("Нужно число, например <code>60</code>.")
        ex(f"UPDATE students SET {field} = ? WHERE id = ? AND tutor_id = ?", val, sid, tutor["id"])
        ex(f"UPDATE lessons SET {field} = ? WHERE student_id = ? AND tutor_id = ? AND start > ? AND status = 'planned'",
           val, sid, tutor["id"], now().strftime(FMT))
    await state.clear()
    text, markup = student_view(tutor, sid)
    await m.answer("✅ Сохранено.\n\n" + text, reply_markup=markup)


async def invite_view(cb: CallbackQuery, tutor, sid: int):
    st = own_student(tutor, sid)
    if not st:
        return await cb.answer("Ученик удалён — ссылка больше не работает", show_alert=True)
    link = await invite_link(st["code"])
    status = ("🔗 Ученик уже подключён. Если он сменил аккаунт или хотите подключить другой — "
              "создайте новую ссылку, старая перестанет работать.") if st["chat_id"] else \
        "Перешлите ссылку ученику — после перехода он будет получать напоминания."
    await edit(cb, f"<b>Ссылка для {esc(st['name'])}</b>\n\n{link}\n\n{status}",
               kb([btn("♻️ Создать новую ссылку", f"sinvnew:{sid}")], [btn("◀️ Назад", f"st:{sid}")]))


@router.callback_query(F.data.startswith("sinv:"))
async def cb_invite(cb: CallbackQuery, tutor):
    await invite_view(cb, tutor, int(cb.data[5:]))


@router.callback_query(F.data.startswith("sinvnew:"))
async def cb_invite_new(cb: CallbackQuery, tutor):
    sid = int(cb.data[8:])
    if not own_student(tutor, sid):
        return await cb.answer("Ученик удалён", show_alert=True)
    ex("UPDATE students SET code = ?, chat_id = NULL WHERE id = ? AND tutor_id = ?", new_code(), sid, tutor["id"])
    await invite_view(cb, tutor, sid)


@router.callback_query(F.data.startswith("sdel:"))
async def cb_student_del(cb: CallbackQuery, tutor):
    sid = int(cb.data[5:])
    st = own_student(tutor, sid)
    if not st:
        return await cb.answer("Ученик уже удалён", show_alert=True)
    await edit(cb, f"Удалить ученика <b>{esc(st['name'])}</b>?\n\n"
                   "Будущие занятия и постоянное расписание удалятся, напоминания прекратятся. "
                   "Прошедшие занятия останутся в статистике.",
               kb([btn("🗑 Да, удалить", f"sdel!:{sid}"), btn("Назад", f"st:{sid}")]))


@router.callback_query(F.data.startswith("sdel!:"))
async def cb_student_del_ok(cb: CallbackQuery, tutor):
    sid = int(cb.data[6:])
    if not own_student(tutor, sid):
        return await cb.answer("Ученик уже удалён", show_alert=True)
    ex("UPDATE students SET archived = 1, code = NULL WHERE id = ? AND tutor_id = ?", sid, tutor["id"])
    ex("DELETE FROM lessons WHERE student_id = ? AND tutor_id = ? AND start > ? AND status = 'planned'",
       sid, tutor["id"], now().strftime(FMT))
    ex("DELETE FROM slots WHERE student_id = ?", sid)
    text, markup = students_view(tutor)
    await edit(cb, "🗑 Ученик удалён.\n\n" + text, markup)


# ───────────────────────── постоянное расписание ─────────────────────────
def slots_view(tutor, sid: int):
    st = own_student(tutor, sid)
    if not st:
        return "Ученик не найден.", None
    slots = q("SELECT * FROM slots WHERE student_id = ? ORDER BY weekday, tm", sid)
    text = f"🗓 <b>Постоянное расписание — {esc(st['name'])}</b>\n\n"
    if slots:
        text += "Занятия автоматически появляются в расписании на 4 недели вперёд. Нажмите ✖️, чтобы убрать день."
    else:
        text += "Пока пусто. Добавьте дни недели и время — занятия будут создаваться автоматически каждую неделю."
    rows = [[btn(f"✖️ {WD_CAP[s['weekday']]} {s['tm']}", f"ssd:{s['id']}")] for s in slots]
    rows.append([btn("➕ Добавить день", f"ssa:{sid}")])
    rows.append([btn("◀️ Карточка ученика", f"st:{sid}")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


@router.callback_query(F.data.startswith("sts:"))
async def cb_slots(cb: CallbackQuery, state: FSMContext, tutor):
    await state.clear()
    sid = int(cb.data[4:])
    if not own_student(tutor, sid):
        return await cb.answer("Ученик удалён", show_alert=True)
    text, markup = slots_view(tutor, sid)
    await edit(cb, text, markup)


@router.callback_query(F.data.startswith("ssa:"))
async def cb_slot_add(cb: CallbackQuery, state: FSMContext, tutor):
    sid = int(cb.data[4:])
    if not own_student(tutor, sid):
        return await cb.answer("Ученик удалён", show_alert=True)
    await state.set_state(SlotAdd.weekday)
    await state.update_data(student_id=sid)
    days = [btn(WD_CAP[i], f"sw:{i}") for i in range(7)]
    await edit(cb, "В какой день недели проходит занятие?",
               kb(days[:4], days[4:], [btn("✖️ Отмена", f"sts:{sid}")]))


@router.callback_query(SlotAdd.weekday, F.data.startswith("sw:"))
async def cb_slot_weekday(cb: CallbackQuery, state: FSMContext):
    wd = int(cb.data[3:])
    await state.update_data(weekday=wd)
    await state.set_state(SlotAdd.time)
    sid = (await state.get_data())["student_id"]
    await edit(cb, f"По {WD_PLURAL[wd]} — во сколько? Напишите время, например <code>18:30</code>.",
               kb([btn("✖️ Отмена", f"sts:{sid}")]))


@router.message(SlotAdd.time)
async def st_slot_time(m: Message, state: FSMContext, tutor):
    tm = parse_time(m.text)
    if not tm:
        return await m.answer("Не понял время. Напишите, например, <code>18:30</code>.")
    data = await state.get_data()
    await state.clear()
    sid, wd = data["student_id"], data["weekday"]
    st = own_student(tutor, sid)
    if not st:
        return await m.answer("Ученик удалён — расписание не добавлено.")
    n = now()
    since = n.date()
    if wd == n.weekday() and tm <= n.strftime("%H:%M"):
        since += timedelta(days=1)  # сегодняшнее время уже прошло
    ex("INSERT INTO slots(student_id, weekday, tm, since) VALUES(?, ?, ?, ?)", sid, wd, tm, since.isoformat())
    ensure_lessons(tutor)
    warn = ""
    nxt = q("SELECT * FROM lessons WHERE student_id = ? AND tutor_id = ? AND start > ? ORDER BY start LIMIT 1",
            sid, tutor["id"], n.strftime(FMT))
    if nxt:
        warn = conflict_warning(tutor, nxt[0]["start"], nxt[0]["duration"], nxt[0]["id"])
    text, markup = slots_view(tutor, sid)
    await m.answer(f"✅ Добавлено: {esc(st['name'])} по {WD_PLURAL[wd]} в {tm}.{warn}\n\n{text}", reply_markup=markup)


@router.callback_query(F.data.startswith("ssd:"))
async def cb_slot_del(cb: CallbackQuery, tutor):
    slot_id = int(cb.data[4:])
    sl = own_slot(tutor, slot_id)
    if not sl:
        return await cb.answer("Уже удалено")
    ex("DELETE FROM lessons WHERE slot_id = ? AND tutor_id = ? AND start > ? AND status = 'planned'",
       slot_id, tutor["id"], now().strftime(FMT))
    ex("DELETE FROM slots WHERE id = ?", slot_id)
    text, markup = slots_view(tutor, sl["student_id"])
    await edit(cb, f"Убрано: {WD_CAP[sl['weekday']]} {sl['tm']}. Будущие занятия в этот день удалены.\n\n" + text, markup)


# ───────────────────────── статистика ─────────────────────────
async def send_stats(tutor, chat_id: int, y: int, m: int, nav: bool, header: str = ""):
    msgs = build_stats(tutor, y, m)
    if header:
        msgs[0] = header + "\n\n" + msgs[0]
    py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
    ny, nm = (y, m + 1) if m < 12 else (y + 1, 1)
    markup = kb([btn(f"◀️ {MONTHS_NOM[pm - 1].capitalize()}", f"stat:{py}-{pm}"),
                 btn(f"{MONTHS_NOM[nm - 1].capitalize()} ▶️", f"stat:{ny}-{nm}")]) if nav else None
    for i, text in enumerate(msgs):
        await send(chat_id, text, reply_markup=markup if i == len(msgs) - 1 else None)


@router.callback_query(F.data.startswith("stat:"))
async def cb_stats(cb: CallbackQuery, tutor):
    y, m = map(int, cb.data[5:].split("-"))
    await cb.answer()
    await send_stats(tutor, cb.message.chat.id, y, m, nav=True)


# ───────────────────────── настройки ─────────────────────────
def settings_view(tutor):
    tutor = get_tutor(tutor["id"])  # могли только что изменить
    text = ("⚙️ <b>Настройки</b>\n\n"
            f"🧑‍🏫 Имя для учеников: <b>{esc(tutor['name'])}</b>\n"
            f"🕐 Часовой пояс: {tz_label(tutor['tz'])}\n"
            f"🌙 Вечерняя сверка занятий: <b>{tutor['evening_time']}</b>\n"
            f"🔔 Напоминания ученикам: в {MORNING_REMINDER} в день занятия и за {REMIND_BEFORE_MIN} мин до начала\n"
            f"📊 Статистика: 1-го числа в {MONTHLY_REPORT_HOUR}:00")
    return text, kb([btn("✏️ Имя", "setname"), btn("🕐 Часовой пояс", "settz")],
                    [btn("🌙 Изменить время сверки", "setev")])


@router.callback_query(F.data == "setname")
async def cb_set_name(cb: CallbackQuery, state: FSMContext):
    await state.set_state(TutorName.value)
    await edit(cb, "Как вас называть в сообщениях ученикам? Например, <code>Анна Сергеевна</code>.",
               kb([btn("✖️ Отмена", "cancel")]))


@router.message(TutorName.value)
async def st_set_name(m: Message, state: FSMContext, tutor):
    name = (m.text or "").strip()
    if not name or len(name) > 60 or name.startswith("/"):
        return await m.answer("Напишите имя текстом (до 60 символов).")
    await state.clear()
    update_tutor(tutor["id"], name=name)
    text, markup = settings_view(tutor)
    await m.answer("✅ Сохранено.\n\n" + text, reply_markup=markup)


@router.callback_query(F.data == "settz")
async def cb_set_tz(cb: CallbackQuery):
    await edit(cb, "Выберите ваш часовой пояс. По нему бот считает время занятий и напоминаний.",
               tz_kb("stz", back="cancel"))


@router.callback_query(F.data.startswith("stz:"))
async def cb_set_tz_val(cb: CallbackQuery, tutor):
    zone_name = cb.data[4:]
    if zone_name not in TZ_NAMES:
        return await cb.answer("Неизвестный часовой пояс", show_alert=True)
    update_tutor(tutor["id"], tz=zone_name)
    text, markup = settings_view(tutor)
    await edit(cb, "✅ Сохранено. Время уже назначенных занятий не меняется.\n\n" + text, markup)


@router.callback_query(F.data == "setev")
async def cb_set_evening(cb: CallbackQuery, state: FSMContext):
    await state.set_state(EveningTime.value)
    await edit(cb, "Во сколько присылать вечернюю сверку? Выберите или напишите время, например <code>21:30</code>.",
               kb([btn("20:00", "setev:20:00"), btn("21:00", "setev:21:00"), btn("22:00", "setev:22:00")],
                  [btn("✖️ Отмена", "cancel")]))


async def save_evening(state: FSMContext, tutor, tm: str):
    await state.clear()
    update_tutor(tutor["id"], evening_time=tm)
    if tm > now().strftime("%H:%M"):
        update_tutor(tutor["id"], evening_sent="")  # чтобы сверка пришла уже сегодня в новое время


@router.callback_query(EveningTime.value, F.data.startswith("setev:"))
async def cb_set_evening_val(cb: CallbackQuery, state: FSMContext, tutor):
    tm = parse_time(cb.data[6:])
    if not tm:
        return await cb.answer()
    await save_evening(state, tutor, tm)
    text, markup = settings_view(tutor)
    await edit(cb, "✅ Сохранено.\n\n" + text, markup)


@router.message(EveningTime.value)
async def st_set_evening(m: Message, state: FSMContext, tutor):
    tm = parse_time(m.text)
    if not tm:
        return await m.answer("Не понял время. Напишите, например, <code>21:30</code>.")
    await save_evening(state, tutor, tm)
    text, markup = settings_view(tutor)
    await m.answer("✅ Сохранено.\n\n" + text, reply_markup=markup)


# ───────────────────────── вечерняя сверка ─────────────────────────
def evening_view(tutor, day: str, done: bool = False):
    rows = q("""SELECT l.*, st.name FROM lessons l JOIN students st ON st.id = l.student_id
                WHERE l.tutor_id = ? AND substr(l.start, 1, 10) = ? ORDER BY l.start""", tutor["id"], day)
    d = date.fromisoformat(day)
    held = [r for r in rows if r["status"] == "planned"]
    missed = [r for r in rows if r["status"] == "cancelled"]
    if done:
        text = (f"🌙 <b>Сверка за {fdate(d)}</b> — готово\n\n"
                f"✅ Проведено: {lessons_word(len(held))}, {money(sum(r['price'] for r in held))}")
        if missed:
            text += "\n❌ Не было: " + ", ".join(f"{esc(r['name'])} ({to_dt(r['start']):%H:%M})" for r in missed)
        return text, kb([btn("✏️ Исправить", f"evedit:{day}")])
    text = (f"🌙 <b>Сверка за {fdate(d)}</b>\n\n"
            f"По расписанию сегодня {lessons_word(len(rows))}. "
            "Если какого-то не было — нажмите на него, отметка сменится на ❌. "
            "Нажмёте ещё раз — вернётся ✅.\n\n"
            "<i>Если ничего не нажимать, все занятия засчитаются как проведённые.</i>")
    buttons = [[btn(f"{'❌' if r['status'] == 'cancelled' else '✅'} {to_dt(r['start']):%H:%M} · {r['name']}",
                    f"ev:{r['id']}")] for r in rows]
    buttons.append([btn("👍 Всё верно", f"evok:{day}")])
    return text, InlineKeyboardMarkup(inline_keyboard=buttons)


@router.callback_query(F.data.startswith("ev:"))
async def cb_evening_toggle(cb: CallbackQuery, tutor):
    lid = int(cb.data[3:])
    l = own_lesson(tutor, lid)
    if not l:
        return await cb.answer("Занятие удалено", show_alert=True)
    ex("UPDATE lessons SET status = ? WHERE id = ? AND tutor_id = ?",
       "planned" if l["status"] == "cancelled" else "cancelled", lid, tutor["id"])
    text, markup = evening_view(tutor, l["start"][:10])
    await edit(cb, text, markup)


@router.callback_query(F.data.startswith("evok:"))
async def cb_evening_ok(cb: CallbackQuery, tutor):
    text, markup = evening_view(tutor, cb.data[5:], done=True)
    await edit(cb, text, markup)


@router.callback_query(F.data.startswith("evedit:"))
async def cb_evening_edit(cb: CallbackQuery, tutor):
    text, markup = evening_view(tutor, cb.data[7:])
    await edit(cb, text, markup)


@router.callback_query()
async def cb_stale(cb: CallbackQuery, state: FSMContext):
    """Кнопка из незавершённого диалога (например, после перезапуска бота) — иначе она «крутится» вечно."""
    await state.clear()
    await cb.answer("Эта кнопка устарела — начните заново из меню.", show_alert=True)
