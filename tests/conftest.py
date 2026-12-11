"""Прогон настоящих обработчиков бота без Telegram: фальшивая сессия записывает отправленное."""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aiogram import Bot  # noqa: E402
from aiogram.client.default import DefaultBotProperties  # noqa: E402
from aiogram.client.session.base import BaseSession  # noqa: E402
from aiogram.types import Chat, Message, Update, User  # noqa: E402

import config  # noqa: E402
import db  # noqa: E402
import main  # noqa: E402
import tg  # noqa: E402
import util  # noqa: E402
from logic import tutor_by_tg  # noqa: E402

ADMIN = 777
config.ADMIN_IDS.add(ADMIN)  # тот же объект множества, что видят main и h_admin

# Понедельник 14.12.2026, 06:30 UTC = 09:30 в Москве = 16:30 во Владивостоке.
NOW_UTC = datetime(2026, 12, 14, 6, 30, tzinfo=timezone.utc)


class FakeSession(BaseSession):
    def __init__(self, sent: list):
        super().__init__()
        self.sent = sent

    async def make_request(self, bot, method, timeout=None):
        name = type(method).__name__
        data = method.model_dump(exclude_none=True)
        self.sent.append((name, data))
        if name == "GetMe":
            return User(id=999, is_bot=True, first_name="bot", username="tutorbot")
        if name in ("SendMessage", "EditMessageText"):
            return Message(message_id=1, date=datetime.now(), chat=Chat(id=data.get("chat_id", 1), type="private"),
                           text=data.get("text", ""))
        return True

    async def stream_content(self, *a, **k):
        yield b""

    async def close(self):
        pass


class Harness:
    def __init__(self):
        self.sent: list = []
        self.dp = main.build_dispatcher()
        self.n = 0

    def _run(self, update: Update):
        asyncio.run(self.dp.feed_update(tg.bot, update))

    def msg(self, uid: int, text: str, username: str | None = None):
        self.n += 1
        entities = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}] if text.startswith("/") else None
        self._run(Update.model_validate({"update_id": self.n, "message": {
            "message_id": self.n, "date": 0, "chat": {"id": uid, "type": "private"},
            "from": {"id": uid, "is_bot": False, "first_name": f"u{uid}", "username": username},
            "text": text, "entities": entities}}))

    def cb(self, uid: int, data: str):
        self.n += 1
        self._run(Update.model_validate({"update_id": self.n, "callback_query": {
            "id": str(self.n), "chat_instance": "c", "data": data,
            "from": {"id": uid, "is_bot": False, "first_name": f"u{uid}"},
            "message": {"message_id": 5, "date": 0, "chat": {"id": uid, "type": "private"}, "text": "old"}}}))

    # что бот отправил
    def to(self, chat_id: int) -> list[str]:
        return [d.get("text", "") for n, d in self.sent
                if n in ("SendMessage", "EditMessageText") and d.get("chat_id") == chat_id]

    def alerts(self) -> list[str]:
        return [d.get("text", "") for n, d in self.sent if n == "AnswerCallbackQuery" and d.get("show_alert")]

    def all_text(self) -> str:
        return "\n".join(d.get("text", "") or "" for _, d in self.sent)

    def last_markup(self, chat_id: int):
        for n, d in reversed(self.sent):
            if n in ("SendMessage", "EditMessageText") and d.get("chat_id") == chat_id:
                return d.get("reply_markup")
        return None

    def clear(self):
        self.sent.clear()


_harness = Harness()
tg.bot = Bot("123:ABC", session=FakeSession(_harness.sent), default=DefaultBotProperties(parse_mode="HTML"))


@pytest.fixture
def h(tmp_path):
    db.init_db(tmp_path / "tutor.db")
    util.freeze(NOW_UTC)
    _harness.dp.fsm.storage.storage.clear()
    _harness.clear()
    yield _harness
    util.freeze(None)
    db.conn.close()


# ───────────────────────── данные для тестов ─────────────────────────
def make_tutor(tg_id: int, name: str, tz: str = "Europe/Moscow"):
    db.ex("INSERT INTO tutors(tg_id, name, tz, evening_time, created) VALUES(?, ?, ?, '21:00', ?)",
          tg_id, name, tz, db.utc_stamp())
    return tutor_by_tg(tg_id)


def make_student(tutor, name: str, chat_id: int | None = None, code: str | None = None) -> int:
    return db.ex("INSERT INTO students(tutor_id, name, price, duration, code, chat_id) VALUES(?, ?, 1000, 60, ?, ?)",
                 tutor["id"], name, code or f"code{name}", chat_id)


def make_lesson(tutor, sid: int, start: str) -> int:
    return db.ex("INSERT INTO lessons(tutor_id, student_id, start, duration, price) VALUES(?, ?, ?, 60, 1000)",
                 tutor["id"], sid, start)
