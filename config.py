"""Настройки из переменных окружения и постоянные значения.

Переменные окружения:
  BOT_TOKEN    — токен бота (на bothost задаётся автоматически)
  DATA_DIR     — папка для базы (на bothost: /app/data, задаётся автоматически)
  TIMEZONE     — часовой пояс по умолчанию, Europe/Moscow
  INVITE_CODE  — если задан, репетиторы регистрируются только по ссылке
                 https://t.me/<бот>?start=t_<INVITE_CODE>; иначе регистрация открыта всем
  ADMIN_IDS    — Telegram ID администраторов через запятую: им доступна команда /admin
  TUTOR_ID     — Telegram ID репетитора из однопользовательской версии бота.
                 При запуске он становится первым репетитором, и ему достаются все
                 ученики, у которых ещё нет репетитора. Для новых установок не нужен.
"""
import os
from pathlib import Path

TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or ""
LEGACY_TUTOR_ID = int(os.getenv("TUTOR_ID", "0") or 0)
DEFAULT_TZ = os.getenv("TIMEZONE", "Europe/Moscow")
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
INVITE_CODE = os.getenv("INVITE_CODE", "").strip()
ADMIN_IDS = {int(x) for x in (os.getenv("ADMIN_IDS", "") + "," + os.getenv("ADMIN_ID", "")).replace(" ", "").split(",")
             if x.isdigit()}

HORIZON_DAYS = 28           # на сколько дней вперёд строить постоянное расписание
REMIND_BEFORE_MIN = 60      # за сколько минут напоминать ученику
MORNING_REMINDER = "09:00"  # утреннее напоминание о занятиях на сегодня
MONTHLY_REPORT_HOUR = 10    # во сколько 1-го числа присылать статистику
DEFAULT_EVENING = "21:00"   # вечерняя сверка по умолчанию
SEND_PAUSE = 0.05           # пауза между рассылками, чтобы не упереться в лимиты Telegram

# Часовые пояса России для выбора кнопками: (город, зона, смещение от UTC).
TIMEZONES = [
    ("Калининград", "Europe/Kaliningrad", 2),
    ("Москва", "Europe/Moscow", 3),
    ("Самара", "Europe/Samara", 4),
    ("Екатеринбург", "Asia/Yekaterinburg", 5),
    ("Омск", "Asia/Omsk", 6),
    ("Новосибирск", "Asia/Novosibirsk", 7),
    ("Иркутск", "Asia/Irkutsk", 8),
    ("Якутск", "Asia/Yakutsk", 9),
    ("Владивосток", "Asia/Vladivostok", 10),
    ("Магадан", "Asia/Magadan", 11),
    ("Камчатка", "Asia/Kamchatka", 12),
]
TZ_NAMES = {z for _, z, _ in TIMEZONES}


def tz_label(zone: str) -> str:
    for city, z, off in TIMEZONES:
        if z == zone:
            return f"{city} (UTC+{off})"
    return zone
