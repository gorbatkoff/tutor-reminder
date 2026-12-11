"""Админка владельца бота: /admin. Доступна только Telegram ID из ADMIN_IDS."""
from __future__ import annotations

import asyncio
from datetime import timedelta

from aiogram import F, Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

from config import ADMIN_IDS, SEND_PAUSE, tz_label
from db import ex, q, q1
from logic import get_tutor
from tg import btn, edit, kb, safe_send
from util import esc, lessons_word, money, utc_now

PAGE = 10


def is_admin(event) -> bool:
    return bool(event.from_user) and event.from_user.id in ADMIN_IDS


router = Router(name="admin")
router.message.filter(is_admin)
router.callback_query.filter(is_admin)


class AdminBroadcast(StatesGroup):
    text = State()


class AdminMessage(StatesGroup):
    text = State()


def _ago(days: int) -> str:
    return (utc_now() - timedelta(days=days)).isoformat(timespec="seconds")


def _ago_date(days: int) -> str:
    return (utc_now() - timedelta(days=days)).date().isoformat()


def _seen(stamp: str | None) -> str:
    if not stamp:
        return "давно"
    day = stamp[:10]
    today = utc_now().date()
    if day == today.isoformat():
        return "сегодня"
    if day == (today - timedelta(days=1)).isoformat():
        return "вчера"
    return f"{day[8:10]}.{day[5:7]}.{day[:4]}"


# ───────────────────────── сводка ─────────────────────────
def summary_view():
    t = q1("""SELECT COUNT(*) AS total,
                     SUM(created >= ?) AS new7, SUM(created >= ?) AS new30,
                     SUM(last_seen >= ?) AS active7, SUM(blocked) AS blocked
              FROM tutors""", _ago(7), _ago(30), _ago(7))
    s = q1("""SELECT COUNT(*) AS total, SUM(chat_id IS NOT NULL) AS linked
              FROM students WHERE archived = 0""")
    today = utc_now().date().isoformat()
    l = q1("""SELECT COUNT(*) AS total,
                     SUM(status = 'planned' AND substr(start, 1, 10) <= ?) AS done,
                     SUM(status = 'cancelled') AS missed,
                     SUM(CASE WHEN status = 'planned' AND substr(start, 1, 10) <= ? THEN price ELSE 0 END) AS revenue
              FROM lessons WHERE substr(start, 1, 10) >= ? AND substr(start, 1, 10) <= ?""",
           today, today, _ago_date(30), today)
    text = ("🛠 <b>Админка</b>\n\n"
            f"🧑‍🏫 Репетиторов: <b>{t['total']}</b> (новых за 7 дней: {t['new7'] or 0}, за 30: {t['new30'] or 0})\n"
            f"🟢 Заходили за 7 дней: {t['active7'] or 0} · 🚫 заблокировано: {t['blocked'] or 0}\n"
            f"👥 Учеников: <b>{s['total']}</b> (подключены к боту: {s['linked'] or 0})\n"
            f"📅 Занятий за 30 дней: {l['total']} (проведено: {l['done'] or 0}, не было: {l['missed'] or 0})\n"
            f"💰 Оборот репетиторов за 30 дней: {money(l['revenue'] or 0)}")
    return text, kb([btn("🧑‍🏫 Репетиторы", "adm:list:0"), btn("📣 Рассылка", "adm:bc")],
                    [btn("🔄 Обновить", "adm:home")])


@router.message(Command("admin"))
async def cmd_admin(m: Message, state: FSMContext):
    await state.clear()
    text, markup = summary_view()
    await m.answer(text, reply_markup=markup)


@router.callback_query(F.data == "adm:home")
async def cb_home(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    text, markup = summary_view()
    await edit(cb, text, markup)


# ───────────────────────── репетиторы ─────────────────────────
def list_view(page: int):
    total = q1("SELECT COUNT(*) AS c FROM tutors")["c"]
    rows = q("""SELECT t.*, (SELECT COUNT(*) FROM students s WHERE s.tutor_id = t.id AND s.archived = 0) AS students
                FROM tutors t ORDER BY t.last_seen IS NULL, t.last_seen DESC, t.id DESC LIMIT ? OFFSET ?""",
             PAGE, page * PAGE)
    pages = max(1, (total + PAGE - 1) // PAGE)
    text = f"🧑‍🏫 <b>Репетиторы</b> ({total}) · стр. {page + 1} из {pages}\n\nСначала те, кто заходил недавно."
    buttons = [[btn(f"{'🚫 ' if r['blocked'] else ''}{r['name']} · {r['students']} уч. · {_seen(r['last_seen'])}",
                    f"adm:t:{r['id']}")] for r in rows]
    nav = []
    if page > 0:
        nav.append(btn("◀️", f"adm:list:{page - 1}"))
    if page + 1 < pages:
        nav.append(btn("▶️", f"adm:list:{page + 1}"))
    if nav:
        buttons.append(nav)
    buttons.append([btn("◀️ Сводка", "adm:home")])
    return text, InlineKeyboardMarkup(inline_keyboard=buttons)


@router.callback_query(F.data.startswith("adm:list:"))
async def cb_list(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    text, markup = list_view(max(0, int(cb.data.split(":")[2])))
    await edit(cb, text, markup)


def tutor_card(tid: int):
    t = get_tutor(tid)
    if not t:
        return "Репетитор не найден.", kb([btn("◀️ Репетиторы", "adm:list:0")])
    s = q1("""SELECT COUNT(*) AS total, SUM(chat_id IS NOT NULL) AS linked
              FROM students WHERE tutor_id = ? AND archived = 0""", tid)
    today = utc_now().date().isoformat()
    l = q1("""SELECT COUNT(*) AS total,
                     SUM(CASE WHEN status = 'planned' AND substr(start, 1, 10) <= ? THEN price ELSE 0 END) AS revenue
              FROM lessons WHERE tutor_id = ? AND substr(start, 1, 10) >= ? AND substr(start, 1, 10) <= ?""",
           today, tid, _ago_date(30), today)
    who = f"@{esc(t['username'])}" if t["username"] else "без username"
    text = (f"🧑‍🏫 <b>{esc(t['name'])}</b>{' · 🚫 заблокирован' if t['blocked'] else ''}\n"
            f"{who} · ID <code>{t['tg_id']}</code>\n\n"
            f"🕐 {tz_label(t['tz'])}\n"
            f"📝 Зарегистрирован: {_seen(t['created'])}\n"
            f"👀 Заходил: {_seen(t['last_seen'])}\n"
            f"👥 Учеников: {s['total']} (подключены: {s['linked'] or 0})\n"
            f"📅 За 30 дней: {lessons_word(l['total'])}, оборот {money(l['revenue'] or 0)}")
    block = btn("✅ Разблокировать", f"adm:unblk:{tid}") if t["blocked"] else btn("🚫 Заблокировать", f"adm:blk:{tid}")
    return text, kb([btn("✉️ Написать", f"adm:msg:{tid}"), block], [btn("◀️ Репетиторы", "adm:list:0")])


@router.callback_query(F.data.startswith("adm:t:"))
async def cb_tutor(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    text, markup = tutor_card(int(cb.data.split(":")[2]))
    await edit(cb, text, markup)


# ───────────────────────── блокировка ─────────────────────────
@router.callback_query(F.data.startswith("adm:blk:"))
async def cb_block(cb: CallbackQuery):
    tid = int(cb.data.split(":")[2])
    t = get_tutor(tid)
    if not t:
        return await cb.answer("Репетитор не найден", show_alert=True)
    await edit(cb, f"Заблокировать <b>{esc(t['name'])}</b>?\n\n"
                   "Бот перестанет отвечать ему как репетитору и прекратит напоминания его ученикам. "
                   "Данные не удаляются — разблокировать можно в любой момент.",
               kb([btn("🚫 Да, заблокировать", f"adm:blk!:{tid}"), btn("Назад", f"adm:t:{tid}")]))


@router.callback_query(F.data.startswith("adm:blk!:"))
async def cb_block_ok(cb: CallbackQuery):
    tid = int(cb.data.split(":")[2])
    ex("UPDATE tutors SET blocked = 1 WHERE id = ?", tid)
    text, markup = tutor_card(tid)
    await edit(cb, "🚫 Заблокирован.\n\n" + text, markup)


@router.callback_query(F.data.startswith("adm:unblk:"))
async def cb_unblock(cb: CallbackQuery):
    tid = int(cb.data.split(":")[2])
    ex("UPDATE tutors SET blocked = 0 WHERE id = ?", tid)
    text, markup = tutor_card(tid)
    await edit(cb, "✅ Разблокирован.\n\n" + text, markup)


# ───────────────────────── сообщение репетитору ─────────────────────────
ADMIN_SIGNATURE = "✉️ <b>Сообщение от администратора бота</b>\n\n"


@router.callback_query(F.data.startswith("adm:msg:"))
async def cb_message(cb: CallbackQuery, state: FSMContext):
    tid = int(cb.data.split(":")[2])
    t = get_tutor(tid)
    if not t:
        return await cb.answer("Репетитор не найден", show_alert=True)
    await state.set_state(AdminMessage.text)
    await state.update_data(tutor_id=tid)
    await edit(cb, f"Напишите сообщение для <b>{esc(t['name'])}</b>. Форматирование сохранится.",
               kb([btn("✖️ Отмена", f"adm:t:{tid}")]))


@router.message(AdminMessage.text)
async def st_message(m: Message, state: FSMContext):
    if not m.text:
        return await m.answer("Нужен текст.")
    tid = (await state.get_data())["tutor_id"]
    await state.clear()
    t = get_tutor(tid)
    ok = bool(t) and await safe_send(t["tg_id"], ADMIN_SIGNATURE + m.html_text)
    await m.answer("✅ Доставлено." if ok else "⚠️ Не доставлено: репетитор, вероятно, заблокировал бота.",
                   reply_markup=kb([btn("◀️ К репетитору", f"adm:t:{tid}")]))


# ───────────────────────── рассылка ─────────────────────────
def _recipients():
    return q("SELECT * FROM tutors WHERE blocked = 0 ORDER BY id")


@router.callback_query(F.data == "adm:bc")
async def cb_broadcast(cb: CallbackQuery, state: FSMContext):
    await state.set_state(AdminBroadcast.text)
    await edit(cb, f"📣 <b>Рассылка всем репетиторам</b> ({len(_recipients())}, кроме заблокированных)\n\n"
                   "Напишите текст. Перед отправкой покажу, как он будет выглядеть.",
               kb([btn("✖️ Отмена", "adm:home")]))


@router.message(AdminBroadcast.text)
async def st_broadcast(m: Message, state: FSMContext):
    if not m.text:
        return await m.answer("Нужен текст.")
    await state.update_data(text=m.html_text)
    n = len(_recipients())
    await m.answer("Так увидят репетиторы:\n\n" + ADMIN_SIGNATURE + m.html_text,
                   reply_markup=kb([btn(f"✅ Отправить ({n})", "adm:bc!"), btn("✖️ Отмена", "adm:home")]))


@router.callback_query(AdminBroadcast.text, F.data == "adm:bc!")
async def cb_broadcast_send(cb: CallbackQuery, state: FSMContext):
    text = (await state.get_data()).get("text")
    await state.clear()
    if not text:
        return await cb.answer("Текст потерялся — начните заново", show_alert=True)
    await cb.answer("Отправляю…")
    await cb.message.edit_reply_markup(reply_markup=None)
    sent = failed = 0
    for t in _recipients():
        if await safe_send(t["tg_id"], ADMIN_SIGNATURE + text):
            sent += 1
        else:
            failed += 1
        await asyncio.sleep(SEND_PAUSE)
    report = f"📣 Рассылка завершена: доставлено {sent}"
    if failed:
        report += f", не доставлено {failed} (заблокировали бота)"
    await cb.message.answer(report, reply_markup=kb([btn("◀️ Сводка", "adm:home")]))
