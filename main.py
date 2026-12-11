"""Telegram-бот для репетиторов: ученики, расписание, напоминания, статистика.

Один бот обслуживает много репетиторов. Кто зарегистрировался — репетитор,
кто перешёл по ссылке-приглашению — ученик. Настройки — в config.py.
"""
from __future__ import annotations

import asyncio
import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties

import db
import h_start
import h_student
import h_tutor
import scheduler
import tg
from config import DATA_DIR, DEFAULT_TZ, LEGACY_TUTOR_ID, TOKEN
from logic import tutor_by_tg
from util import reset_tz, use_tz

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tutor-bot")


async def tutor_context(handler, event, data):
    """Перед каждым событием: кто пишет (репетитор или нет) и в каком часовом поясе считать время."""
    user = data.get("event_from_user")
    tutor = tutor_by_tg(user.id) if user else None
    data["tutor"] = tutor
    token = use_tz(tutor["tz"] if tutor else DEFAULT_TZ)
    try:
        return await handler(event, data)
    finally:
        reset_tz(token)


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher()
    dp.update.outer_middleware(tutor_context)
    dp.include_routers(h_start.router, h_tutor.router, h_student.router)
    return dp


async def main():
    if not TOKEN:
        raise SystemExit("Не задан BOT_TOKEN")
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db.init_db(DATA_DIR / "tutor.db")
    db.adopt_legacy(LEGACY_TUTOR_ID, DEFAULT_TZ)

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
