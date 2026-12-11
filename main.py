"""Telegram-бот для репетиторов: ученики, расписание, напоминания, статистика.

Один бот обслуживает много репетиторов. Кто зарегистрировался — репетитор,
кто перешёл по ссылке-приглашению — ученик. Настройки — в config.py.
"""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.types import ReplyKeyboardRemove, Update

import db
import h_admin
import h_start
import h_student
import h_tutor
import scheduler
import tg
from config import ADMIN_IDS, DATA_DIR, DEFAULT_TZ, LEGACY_TUTOR_ID, TOKEN
from logic import tutor_by_tg
from tg import BTN_MY
from util import reset_tz, use_tz

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tutor-bot")


BLOCKED_TEXT = "Ваш аккаунт репетитора заблокирован. Если это ошибка — напишите администратору бота."


def _touch(tutor, user):
    """Последний визит и username — для админки. Пишем в базу не чаще раза в час."""
    stamp = db.utc_stamp()
    if (tutor["last_seen"] or "")[:13] != stamp[:13] or tutor["username"] != user.username:
        db.ex("UPDATE tutors SET last_seen = ?, username = ? WHERE id = ?", stamp, user.username, tutor["id"])


def _student_request(update: Update) -> bool:
    return bool(update.message and update.message.text in (BTN_MY, "/my"))


async def tutor_context(handler, event: Update, data):
    """Перед каждым событием: кто пишет (репетитор или нет) и в каком часовом поясе считать время."""
    user = data.get("event_from_user")
    tutor = tutor_by_tg(user.id) if user else None
    if tutor:
        _touch(tutor, user)
        if tutor["blocked"] and user.id not in ADMIN_IDS:
            if not _student_request(event):  # как ученик заблокированный репетитор по-прежнему может смотреть занятия
                if event.message:
                    await event.message.answer(BLOCKED_TEXT, reply_markup=ReplyKeyboardRemove())
                elif event.callback_query:
                    await event.callback_query.answer(BLOCKED_TEXT, show_alert=True)
                return None
            tutor = None
    data["tutor"] = tutor
    token = use_tz(tutor["tz"] if tutor else DEFAULT_TZ)
    try:
        return await handler(event, data)
    finally:
        reset_tz(token)


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher()
    dp.update.outer_middleware(tutor_context)
    dp.include_routers(h_admin.router, h_start.router, h_tutor.router, h_student.router)
    return dp


async def main():
    if not TOKEN:
        raise SystemExit("Не задан BOT_TOKEN")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db.init_db(DATA_DIR / "tutor.db")
    db.adopt_legacy(LEGACY_TUTOR_ID, DEFAULT_TZ)
    if not ADMIN_IDS:
        log.info("ADMIN_IDS не задан — админка /admin выключена")

    tg.bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = build_dispatcher()
    # Ждём, пока Telegram станет доступен, вместо падения на первом таймауте.
    delay = 5
    while True:
        try:
            await tg.bot.delete_webhook(drop_pending_updates=False)
            break
        except Exception as e:
            log.warning("Нет связи с Telegram (%s), повтор через %s c", e, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
    asyncio.create_task(scheduler.scheduler())
    await dp.start_polling(tg.bot)


if __name__ == "__main__":
    asyncio.run(main())
