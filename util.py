"""Время (в часовом поясе текущего репетитора), форматирование и разбор ввода."""
from __future__ import annotations

import contextvars
import html
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from config import DEFAULT_TZ

FMT = "%Y-%m-%d %H:%M"
WD_SHORT = ["пн", "вт", "ср", "чт", "пт", "сб", "вс"]
WD_CAP = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]
WD_PLURAL = ["понедельникам", "вторникам", "средам", "четвергам", "пятницам", "субботам", "воскресеньям"]
MONTHS_GEN = ["января", "февраля", "марта", "апреля", "мая", "июня", "июля",
              "августа", "сентября", "октября", "ноября", "декабря"]
MONTHS_NOM = ["январь", "февраль", "март", "апрель", "май", "июнь", "июль",
              "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
MONTHS_PREP = ["январе", "феврале", "марте", "апреле", "мае", "июне", "июле",
               "августе", "сентябре", "октябре", "ноябре", "декабре"]


# ───────────────────────── время ─────────────────────────
# Время занятий хранится строками в местном времени репетитора.
# Часовой пояс текущего репетитора лежит в contextvar: его ставит middleware на каждое
# сообщение и планировщик на каждого репетитора, а now() отдаёт время в этом поясе.
def zone(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or DEFAULT_TZ)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(DEFAULT_TZ)


_tz: contextvars.ContextVar[ZoneInfo] = contextvars.ContextVar("tz", default=zone(DEFAULT_TZ))
_frozen: datetime | None = None  # для тестов


def use_tz(name: str | None):
    return _tz.set(zone(name))


def reset_tz(token):
    _tz.reset(token)


def freeze(moment_utc: datetime | None):
    """Тесты: зафиксировать текущее время (aware datetime в UTC) или снять фиксацию (None)."""
    global _frozen
    _frozen = moment_utc


def utc_now() -> datetime:
    return (_frozen or datetime.now(timezone.utc)).replace(microsecond=0)


def now() -> datetime:
    return utc_now().astimezone(_tz.get()).replace(tzinfo=None, second=0, microsecond=0)


def to_dt(s: str) -> datetime:
    return datetime.strptime(s, FMT)


# ───────────────────────── форматирование ─────────────────────────
def fdate(d) -> str:
    return f"{WD_SHORT[d.weekday()]}, {d.day} {MONTHS_GEN[d.month - 1]}"


def flesson_time(start: str, duration: int) -> str:
    s = to_dt(start)
    e = s + timedelta(minutes=duration)
    return f"{s:%H:%M}–{e:%H:%M}"


def money(n: int) -> str:
    return f"{n:,}".replace(",", " ") + " ₽"


def plural(n: int, one: str, few: str, many: str) -> str:
    n10, n100 = n % 10, n % 100
    if n10 == 1 and n100 != 11:
        return one
    if 2 <= n10 <= 4 and not 12 <= n100 <= 14:
        return few
    return many


def lessons_word(n: int) -> str:
    return f"{n} {plural(n, 'занятие', 'занятия', 'занятий')}"


def esc(s) -> str:
    return html.escape(str(s))


def status_icon(lesson) -> str:
    if lesson["status"] == "cancelled":
        return "❌"
    return "✅" if to_dt(lesson["start"]) <= now() else "🕒"


def status_text(lesson) -> str:
    past = to_dt(lesson["start"]) <= now()
    if lesson["status"] == "cancelled":
        return "❌ Не было" if past else "❌ Отменено"
    return "✅ Проведено" if past else "🕒 Запланировано"


# ───────────────────────── разбор ввода ─────────────────────────
def parse_time(text: str):
    m = re.fullmatch(r"\s*(\d{1,2})(?:[:.\s-]?(\d{2}))?\s*", text or "")
    if not m:
        return None
    h, mi = int(m.group(1)), int(m.group(2) or 0)
    if h > 23 or mi > 59:
        return None
    return f"{h:02d}:{mi:02d}"


def parse_date(text: str):
    m = re.fullmatch(r"\s*(\d{1,2})[./-](\d{1,2})(?:[./-](\d{2,4}))?\s*", text or "")
    if not m:
        return None
    d, mo = int(m.group(1)), int(m.group(2))
    y = m.group(3)
    today = now().date()
    try:
        if y:
            y = int(y)
            return date(y + 2000 if y < 100 else y, mo, d)
        res = date(today.year, mo, d)
        if res < today - timedelta(days=180):
            res = date(today.year + 1, mo, d)
        return res
    except ValueError:
        return None


def parse_int(text: str):
    t = re.sub(r"[\s₽рруб.]", "", (text or "").lower())
    return int(t) if t.isdigit() else None
