"""Telegram: объект бота, клавиатуры, отправка сообщений."""
from __future__ import annotations

import logging
from datetime import timedelta

from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.types import CallbackQuery
from aiogram.types import InlineKeyboardButton as IB
from aiogram.types import InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup

from config import TIMEZONES
from db import q1
from util import WD_CAP, now

log = logging.getLogger("tutor-bot")
bot: Bot | None = None  # создаётся в main()

BTN_SCHEDULE, BTN_ADD, BTN_STUDENTS, BTN_STATS, BTN_SETTINGS = (
    "📅 Расписание", "➕ Занятие", "👥 Ученики", "📊 Статистика", "⚙️ Настройки")
BTN_MY = "📅 Мои занятия"

TUTOR_MENU = ReplyKeyboardMarkup(
    keyboard=[[KeyboardButton(text=BTN_SCHEDULE), KeyboardButton(text=BTN_ADD)],
              [KeyboardButton(text=BTN_STUDENTS), KeyboardButton(text=BTN_STATS)],
              [KeyboardButton(text=BTN_SETTINGS)]],
    resize_keyboard=True, is_persistent=True)
STUDENT_MENU = ReplyKeyboardMarkup(keyboard=[[KeyboardButton(text=BTN_MY)]], resize_keyboard=True, is_persistent=True)


def kb(*rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[list(r) for r in rows if r])


def btn(text, data) -> IB:
    return IB(text=text, callback_data=data)


CANCEL_KB = kb([btn("✖️ Отмена", "cancel")])


def dates_kb(back: str) -> InlineKeyboardMarkup:
    today = now().date()
    buttons = []
    for i in range(14):
        d = today + timedelta(days=i)
        label = "Сегодня" if i == 0 else "Завтра" if i == 1 else f"{WD_CAP[d.weekday()]} {d:%d.%m}"
        buttons.append(btn(label, f"d:{d.isoformat()}"))
    rows = [buttons[i:i + 3] for i in range(0, len(buttons), 3)]
    rows.append([btn("✖️ Отмена", back)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def tz_kb(prefix: str, back: str | None = None) -> InlineKeyboardMarkup:
    buttons = [btn(f"{city} (UTC+{off})", f"{prefix}:{z}") for city, z, off in TIMEZONES]
    rows = [buttons[i:i + 2] for i in range(0, len(buttons), 2)]
    if back:
        rows.append([btn("✖️ Отмена", back)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def menu_for(chat_id: int) -> ReplyKeyboardMarkup:
    """Клавиатура для сообщения человеку: репетитору не подменяем его меню на ученическое."""
    return TUTOR_MENU if q1("SELECT 1 FROM tutors WHERE tg_id = ?", chat_id) else STUDENT_MENU


async def safe_send(chat_id: int, text: str, **kw) -> bool:
    try:
        await bot.send_message(chat_id, text, **kw)
        return True
    except (TelegramForbiddenError, TelegramBadRequest) as e:
        log.warning("Не удалось отправить сообщение %s: %s", chat_id, e)
        return False


async def send(chat_id: int, text: str, **kw):
    return await bot.send_message(chat_id, text, **kw)


async def edit(cb: CallbackQuery, text: str, markup=None):
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            await cb.message.answer(text, reply_markup=markup)
    await cb.answer()


async def invite_link(code: str) -> str:
    return f"https://t.me/{(await bot.me()).username}?start=s_{code}"
