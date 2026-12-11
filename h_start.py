"""/start: вход ученика по ссылке-приглашению и регистрация репетитора."""
from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, Message

from config import DEFAULT_EVENING, INVITE_CODE, TZ_NAMES
from db import ex, q1, utc_stamp
from logic import tutor_by_tg
from tg import (BTN_ADD, BTN_MY, BTN_SCHEDULE, BTN_SETTINGS, BTN_STATS, BTN_STUDENTS, STUDENT_MENU, TUTOR_MENU,
                btn, kb, safe_send, tz_kb)
from util import esc

router = Router(name="start")


class Reg(StatesGroup):
    name = State()
    tz = State()


def tutor_welcome() -> str:
    return ("Привет! 👋 Я помогу вести учеников и занятия.\n\n"
            f"<b>{BTN_STUDENTS}</b> — добавить ученика, цену, постоянное расписание и ссылку-приглашение.\n"
            f"<b>{BTN_ADD}</b> — разовое занятие или отработка.\n"
            f"<b>{BTN_SCHEDULE}</b> — занятия на неделю: перенести, отменить, изменить цену.\n"
            f"<b>{BTN_STATS}</b> — итоги за любой месяц.\n"
            f"<b>{BTN_SETTINGS}</b> — ваше имя для учеников, часовой пояс, время вечерней сверки.\n\n"
            "Каждый вечер я пришлю список занятий за день — отметите те, которых не было. "
            "1-го числа пришлю статистику за прошедший месяц.")


@router.message(CommandStart())
async def cmd_start(m: Message, command: CommandObject, state: FSMContext, tutor=None):
    await state.clear()
    arg = command.args or ""
    uid = m.from_user.id

    if arg.startswith("s_"):
        return await join_by_link(m, arg[2:], tutor)

    if tutor:
        return await m.answer(tutor_welcome(), reply_markup=TUTOR_MENU)

    if arg.startswith("t_"):
        if INVITE_CODE and arg[2:] == INVITE_CODE:
            return await ask_name(m, state)
        return await m.answer("Ссылка для регистрации недействительна.")

    if q1("SELECT 1 FROM students WHERE chat_id = ? AND archived = 0", uid):
        return await m.answer("С возвращением! Ваше расписание — по кнопке ниже.", reply_markup=STUDENT_MENU)

    text = ("Здравствуйте! Это бот для репетиторов и их учеников.\n\n"
            "Если вы ученик — перейдите по ссылке-приглашению от вашего преподавателя.")
    if INVITE_CODE:
        return await m.answer(text)
    await m.answer(text + "\nЕсли вы репетитор — зарегистрируйтесь, это займёт минуту.",
                   reply_markup=kb([btn("🧑‍🏫 Я репетитор", "reg")]))


async def join_by_link(m: Message, code: str, tutor):
    uid = m.from_user.id
    st = q1("""SELECT st.*, t.tg_id AS tutor_tg, t.name AS tutor_name FROM students st
               JOIN tutors t ON t.id = st.tutor_id WHERE st.code = ? AND st.archived = 0""", code)
    if not st:
        return await m.answer("Ссылка недействительна или устарела. Попросите у преподавателя новую.")
    if tutor and tutor["id"] == st["tutor_id"]:
        # Репетитор открыл ссылку своего ученика — не привязываем её аккаунт к ученику.
        return await m.answer(
            f"Это ссылка-приглашение для ученика <b>{esc(st['name'])}</b> — её нужно отправить ему. "
            "Вы преподаватель, поэтому к вашему аккаунту она не привязывается.",
            reply_markup=TUTOR_MENU)
    if st["chat_id"] and st["chat_id"] != uid:
        return await m.answer("Эта ссылка уже использована другим аккаунтом. Попросите у преподавателя новую.")
    newly = st["chat_id"] != uid
    ex("UPDATE students SET chat_id = ? WHERE id = ?", uid, st["id"])
    hint = "Ваше расписание как ученика — команда /my." if tutor else f"Ваше расписание — по кнопке «{BTN_MY}»."
    await m.answer(
        f"Здравствуйте, {esc(st['name'])}! 👋\n\n"
        f"Вы подключены к расписанию занятий у <b>{esc(st['tutor_name'])}</b>. "
        "В день занятия я напомню о нём утром и ещё раз за час до начала.\n\n" + hint,
        reply_markup=TUTOR_MENU if tutor else STUDENT_MENU)
    if newly:
        who = f"@{m.from_user.username}" if m.from_user.username else esc(m.from_user.full_name)
        await safe_send(st["tutor_tg"], f"🔗 <b>{esc(st['name'])}</b> подключился к боту ({who}). "
                                        "Теперь он будет получать напоминания о занятиях.")


# ───────────────────────── регистрация репетитора ─────────────────────────
@router.callback_query(F.data == "reg")
async def cb_register(cb: CallbackQuery, state: FSMContext, tutor=None):
    if tutor:
        return await cb.answer("Вы уже зарегистрированы", show_alert=True)
    if INVITE_CODE:
        return await cb.answer("Регистрация только по приглашению", show_alert=True)
    await cb.answer()
    await ask_name(cb.message, state)


async def ask_name(target: Message, state: FSMContext):
    await state.set_state(Reg.name)
    await target.answer("<b>Регистрация</b> · шаг 1 из 2\n\n"
                        "Как вас называть в сообщениях ученикам? Например, <code>Анна Сергеевна</code>.")


@router.message(Reg.name)
async def st_reg_name(m: Message, state: FSMContext):
    name = (m.text or "").strip()
    if not name or len(name) > 60 or name.startswith("/"):
        return await m.answer("Напишите имя текстом (до 60 символов).")
    await state.update_data(name=name)
    await state.set_state(Reg.tz)
    await m.answer("<b>Регистрация</b> · шаг 2 из 2\n\n"
                   "В каком часовом поясе вы живёте? По нему я буду считать время занятий и напоминаний.",
                   reply_markup=tz_kb("rtz"))


@router.message(Reg.tz)
async def st_reg_tz_text(m: Message):
    await m.answer("Выберите часовой пояс кнопкой выше.")


@router.callback_query(Reg.tz, F.data.startswith("rtz:"))
async def cb_reg_tz(cb: CallbackQuery, state: FSMContext):
    zone_name = cb.data[4:]
    if zone_name not in TZ_NAMES:
        return await cb.answer("Неизвестный часовой пояс", show_alert=True)
    data = await state.get_data()
    await state.clear()
    if not tutor_by_tg(cb.from_user.id):
        ex("INSERT INTO tutors(tg_id, name, tz, evening_time, created) VALUES(?, ?, ?, ?, ?)",
           cb.from_user.id, data["name"], zone_name, DEFAULT_EVENING, utc_stamp())
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    await cb.message.answer("✅ Готово, вы зарегистрированы.\n\n" + tutor_welcome(), reply_markup=TUTOR_MENU)
