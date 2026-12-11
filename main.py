"""Telegram-бот для репетитора: ученики, расписание, напоминания, статистика.

Переменные окружения:
  BOT_TOKEN  — токен бота (на bothost задаётся автоматически)
  TUTOR_ID   — Telegram ID репетитора (узнать: написать боту /start)
  TIMEZONE   — часовой пояс, по умолчанию Europe/Moscow
  DATA_DIR   — папка для базы (на bothost: /app/data, задаётся автоматически)
"""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re
import secrets
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.exceptions import TelegramBadRequest, TelegramForbiddenError
from aiogram.filters import CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.types import CallbackQuery
from aiogram.types import InlineKeyboardButton as IB
from aiogram.types import InlineKeyboardMarkup, KeyboardButton, Message, ReplyKeyboardMarkup

# ───────────────────────── настройки ─────────────────────────
TOKEN = os.getenv("BOT_TOKEN") or os.getenv("TELEGRAM_BOT_TOKEN") or ""
TUTOR_ID = int(os.getenv("TUTOR_ID", "0") or 0)
TZ = ZoneInfo(os.getenv("TIMEZONE", "Europe/Moscow"))
DATA_DIR = Path(os.getenv("DATA_DIR", "data"))
HORIZON_DAYS = 28          # на сколько дней вперёд строить постоянное расписание
REMIND_BEFORE_MIN = 60     # за сколько минут напоминать ученику
MORNING_REMINDER = "09:00"  # утреннее напоминание ученику о занятиях на сегодня
MONTHLY_REPORT_HOUR = 10   # во сколько 1-го числа присылать статистику

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("tutor-bot")

# ───────────────────────── база данных ─────────────────────────
DATA_DIR.mkdir(parents=True, exist_ok=True)
db = sqlite3.connect(DATA_DIR / "tutor.db", check_same_thread=False)
db.row_factory = sqlite3.Row
db.executescript(
    """
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS students(
        id INTEGER PRIMARY KEY, name TEXT NOT NULL, price INTEGER NOT NULL,
        duration INTEGER NOT NULL DEFAULT 60, code TEXT UNIQUE, chat_id INTEGER,
        archived INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS slots(
        id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, weekday INTEGER NOT NULL,
        tm TEXT NOT NULL, since TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS slot_gen(slot_id INTEGER, day TEXT, PRIMARY KEY(slot_id, day));
    CREATE TABLE IF NOT EXISTS lessons(
        id INTEGER PRIMARY KEY, student_id INTEGER NOT NULL, start TEXT NOT NULL,
        duration INTEGER NOT NULL, price INTEGER NOT NULL,
        status TEXT NOT NULL DEFAULT 'planned', slot_id INTEGER,
        reminded INTEGER NOT NULL DEFAULT 0);
    CREATE INDEX IF NOT EXISTS lessons_start ON lessons(start);
    CREATE TABLE IF NOT EXISTS settings(k TEXT PRIMARY KEY, v TEXT);
    """
)


def q(sql, *a):
    return db.execute(sql, a).fetchall()


def q1(sql, *a):
    return db.execute(sql, a).fetchone()


def ex(sql, *a):
    cur = db.execute(sql, a)
    db.commit()
    return cur.lastrowid


def get_setting(k, default=None):
    r = q1("SELECT v FROM settings WHERE k=?", k)
    return r["v"] if r else default


def set_setting(k, v):
    ex("INSERT INTO settings(k, v) VALUES(?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", k, v)


# ───────────────────────── время и форматирование ─────────────────────────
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


def now() -> datetime:
    return datetime.now(TZ).replace(tzinfo=None, second=0, microsecond=0)


def to_dt(s: str) -> datetime:
    return datetime.strptime(s, FMT)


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


def status_icon(lesson) -> str:
    if lesson["status"] == "cancelled":
        return "❌"
    return "✅" if to_dt(lesson["start"]) <= now() else "🕒"


def status_text(lesson) -> str:
    past = to_dt(lesson["start"]) <= now()
    if lesson["status"] == "cancelled":
        return "❌ Не было" if past else "❌ Отменено"
    return "✅ Проведено" if past else "🕒 Запланировано"


# ───────────────────────── логика ─────────────────────────
def ensure_lessons():
    """Создаёт занятия из постоянного расписания на HORIZON_DAYS вперёд."""
    today = now().date()
    slots = q("""SELECT sl.*, st.price, st.duration FROM slots sl
                 JOIN students st ON st.id = sl.student_id WHERE st.archived = 0""")
    for sl in slots:
        for i in range(HORIZON_DAYS):
            d = today + timedelta(days=i)
            if d.weekday() != sl["weekday"] or d.isoformat() < sl["since"]:
                continue
            cur = db.execute("INSERT OR IGNORE INTO slot_gen(slot_id, day) VALUES(?, ?)", (sl["id"], d.isoformat()))
            if cur.rowcount:
                db.execute(
                    "INSERT INTO lessons(student_id, start, duration, price, slot_id) VALUES(?, ?, ?, ?, ?)",
                    (sl["student_id"], f"{d.isoformat()} {sl['tm']}", sl["duration"], sl["price"], sl["id"]),
                )
    db.commit()


def new_code() -> str:
    return secrets.token_urlsafe(8).replace("-", "x").replace("_", "y")


def conflicts(start: str, duration: int, exclude_id: int = 0):
    """Занятия, пересекающиеся по времени с указанным интервалом."""
    s = to_dt(start)
    e = s + timedelta(minutes=duration)
    day = start[:10]
    res = []
    for r in q("""SELECT l.*, st.name FROM lessons l JOIN students st ON st.id = l.student_id
                  WHERE substr(l.start, 1, 10) = ? AND l.status = 'planned' AND l.id != ?""", day, exclude_id):
        rs = to_dt(r["start"])
        if rs < e and s < rs + timedelta(minutes=r["duration"]):
            res.append(r)
    return res


def active_student(sid: int):
    """Ученик, если он существует и не удалён (кнопки в старых сообщениях могут ссылаться на удалённого)."""
    return q1("SELECT * FROM students WHERE id = ? AND archived = 0", sid)


def get_lesson(lid: int):
    return q1("""SELECT l.*, st.name, st.chat_id FROM lessons l
                 JOIN students st ON st.id = l.student_id WHERE l.id = ?""", lid)


def month_bounds(y: int, m: int):
    start = date(y, m, 1)
    end = date(y + (m == 12), m % 12 + 1, 1)
    return start, end


def build_stats(y: int, m: int) -> list[str]:
    """Статистика за месяц. Возвращает список сообщений (с учётом лимита Telegram)."""
    start, end = month_bounds(y, m)
    rows = q("""SELECT l.*, st.name FROM lessons l JOIN students st ON st.id = l.student_id
                WHERE l.start >= ? AND l.start < ? ORDER BY st.name COLLATE NOCASE, l.start""",
             start.isoformat(), end.isoformat())
    n = now()
    title = f"📊 <b>Статистика за {MONTHS_NOM[m - 1]} {y}</b>"
    if not rows:
        return [f"{title}\n\nВ {MONTHS_PREP[m - 1]} занятий не было."]

    by_student: dict[int, list] = {}
    for r in rows:
        by_student.setdefault(r["student_id"], []).append(r)

    tot_done = tot_sum = tot_missed = tot_future = tot_future_sum = 0
    blocks = []
    for lessons in by_student.values():
        done = [r for r in lessons if r["status"] == "planned" and to_dt(r["start"]) <= n]
        future = [r for r in lessons if r["status"] == "planned" and to_dt(r["start"]) > n]
        missed = [r for r in lessons if r["status"] == "cancelled"]
        s = sum(r["price"] for r in done)
        tot_done += len(done)
        tot_sum += s
        tot_missed += len(missed)
        tot_future += len(future)
        tot_future_sum += sum(r["price"] for r in future)

        head = f"👤 <b>{esc(lessons[0]['name'])}</b> — {lessons_word(len(done))}, {money(s)}"
        extra = []
        if missed:
            extra.append(f"не было: {len(missed)}")
        if future:
            extra.append(f"впереди: {len(future)}")
        if extra:
            head += f"\n<i>{', '.join(extra)}</i>"
        lines = []
        for r in lessons:
            d = to_dt(r["start"])
            line = f"{status_icon(r)} {WD_SHORT[d.weekday()]} {d:%d.%m} · {flesson_time(r['start'], r['duration'])} · {money(r['price'])}"
            if r["status"] == "cancelled":
                line = f"❌ <s>{WD_SHORT[d.weekday()]} {d:%d.%m} · {d:%H:%M}</s> — не было"
            lines.append(line)
        blocks.append(f"{head}\n<blockquote expandable>" + "\n".join(lines) + "</blockquote>")

    summary = [title, "", f"✅ Проведено: <b>{lessons_word(tot_done)}</b>", f"💰 Заработано: <b>{money(tot_sum)}</b>"]
    if tot_missed:
        summary.append(f"❌ Не было: {lessons_word(tot_missed)}")
    if tot_future:
        summary.append(f"🕒 Ещё запланировано: {lessons_word(tot_future)} на {money(tot_future_sum)}")
    summary.append(f"👥 Учеников: {len(by_student)}")
    summary.append("\nПодробности по каждому ученику — нажмите на цитату, чтобы развернуть.")

    messages, cur = [], "\n".join(summary)
    for b in blocks:
        if len(cur) + len(b) + 2 > 3900:
            messages.append(cur)
            cur = b
        else:
            cur += "\n\n" + b
    messages.append(cur)
    return messages


# ───────────────────────── клавиатуры ─────────────────────────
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


CANCEL_KB = kb([btn("✖️ Отмена", "cancel")])


# ───────────────────────── состояния ─────────────────────────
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


# ───────────────────────── роутеры ─────────────────────────
common = Router()
tutor = Router()
tutor.message.filter(F.from_user.id == TUTOR_ID)
tutor.callback_query.filter(F.from_user.id == TUTOR_ID)
student_r = Router()

bot: Bot  # создаётся в main()


async def safe_send(chat_id: int, text: str, **kw):
    try:
        await bot.send_message(chat_id, text, **kw)
        return True
    except (TelegramForbiddenError, TelegramBadRequest) as e:
        log.warning("Не удалось отправить сообщение %s: %s", chat_id, e)
        return False


async def edit(cb: CallbackQuery, text: str, markup=None):
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest as e:
        if "not modified" not in str(e):
            await cb.message.answer(text, reply_markup=markup)
    await cb.answer()


async def notify_student(lesson_id: int, text: str):
    l = get_lesson(lesson_id)
    if l and l["chat_id"]:
        await safe_send(l["chat_id"], text, reply_markup=STUDENT_MENU)


# ───────────────────────── /start ─────────────────────────
@common.message(CommandStart())
async def cmd_start(m: Message, command: CommandObject, state: FSMContext):
    await state.clear()
    arg = command.args or ""
    uid = m.from_user.id

    if arg.startswith("s_"):
        st = q1("SELECT * FROM students WHERE code = ? AND archived = 0", arg[2:])
        if not st:
            await m.answer("Ссылка недействительна или устарела. Попросите у преподавателя новую.")
            return
        if uid == TUTOR_ID:
            # Репетитор открыл ссылку своего ученика — не привязываем её аккаунт к ученику.
            await m.answer(
                f"Это ссылка-приглашение для ученика <b>{esc(st['name'])}</b> — её нужно отправить ему. "
                "Вы преподаватель, поэтому к вашему аккаунту она не привязывается.",
                reply_markup=TUTOR_MENU)
            return
        if st["chat_id"] and st["chat_id"] != uid:
            await m.answer("Эта ссылка уже использована другим аккаунтом. Попросите у преподавателя новую.")
            return
        ex("UPDATE students SET chat_id = ? WHERE id = ?", uid, st["id"])
        await m.answer(
            f"Здравствуйте, {esc(st['name'])}! 👋\n\n"
            "Вы подключены к расписанию занятий. В день занятия я напомню о нём утром в 9:00 и ещё раз за час до начала.\n\n"
            f"Ваше расписание — по кнопке «{BTN_MY}».",
            reply_markup=STUDENT_MENU)
        if TUTOR_ID and uid != TUTOR_ID:
            who = f"@{m.from_user.username}" if m.from_user.username else esc(m.from_user.full_name)
            await safe_send(TUTOR_ID, f"🔗 <b>{esc(st['name'])}</b> подключился к боту ({who}). "
                                      "Теперь он будет получать напоминания о занятиях.")
        return

    if not TUTOR_ID:
        await m.answer(f"Бот ещё не настроен.\n\nВаш Telegram ID: <code>{uid}</code>\n"
                       "Укажите его в переменной окружения <code>TUTOR_ID</code> и перезапустите бота.")
        return

    if uid == TUTOR_ID:
        await m.answer(
            "Привет! 👋 Я помогу вести учеников и занятия.\n\n"
            f"<b>{BTN_STUDENTS}</b> — добавить ученика, цену, постоянное расписание и ссылку-приглашение.\n"
            f"<b>{BTN_ADD}</b> — разовое занятие или отработка.\n"
            f"<b>{BTN_SCHEDULE}</b> — занятия на неделю: перенести, отменить, изменить цену.\n"
            f"<b>{BTN_STATS}</b> — итоги за любой месяц.\n\n"
            "Каждый вечер я пришлю список занятий за день — отметите те, которых не было. "
            "1-го числа пришлю статистику за прошедший месяц.",
            reply_markup=TUTOR_MENU)
        return

    if q1("SELECT 1 FROM students WHERE chat_id = ? AND archived = 0", uid):
        await m.answer("С возвращением! Ваше расписание — по кнопке ниже.", reply_markup=STUDENT_MENU)
    else:
        await m.answer("Здравствуйте! Это бот для учеников. Чтобы подключиться, "
                       "перейдите по ссылке-приглашению от вашего преподавателя.")


# ───────────────────────── меню репетитора ─────────────────────────
@tutor.message(F.text == BTN_SCHEDULE)
async def menu_schedule(m: Message, state: FSMContext):
    await state.clear()
    text, markup = schedule_view(0)
    await m.answer(text, reply_markup=markup)


@tutor.message(F.text == BTN_STUDENTS)
async def menu_students(m: Message, state: FSMContext):
    await state.clear()
    text, markup = students_view()
    await m.answer(text, reply_markup=markup)


@tutor.message(F.text == BTN_ADD)
async def menu_add(m: Message, state: FSMContext):
    await state.clear()
    students = q("SELECT * FROM students WHERE archived = 0 ORDER BY name COLLATE NOCASE")
    if not students:
        await m.answer("Сначала добавьте ученика.", reply_markup=kb([btn("➕ Новый ученик", "stnew")]))
        return
    await state.set_state(LessonFlow.student)
    await state.update_data(mode="add")
    rows = [[btn(s["name"], f"al:{s['id']}")] for s in students]
    rows.append([btn("✖️ Отмена", "cancel")])
    await m.answer("<b>Новое занятие</b>\n\nДля какого ученика?", reply_markup=InlineKeyboardMarkup(inline_keyboard=rows))


@tutor.message(F.text == BTN_STATS)
async def menu_stats(m: Message, state: FSMContext):
    await state.clear()
    n = now()
    await send_stats(m.chat.id, n.year, n.month, nav=True)


@tutor.message(F.text == BTN_SETTINGS)
async def menu_settings(m: Message, state: FSMContext):
    await state.clear()
    text, markup = settings_view()
    await m.answer(text, reply_markup=markup)


@tutor.callback_query(F.data == "cancel")
async def cb_cancel(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    await edit(cb, "Действие отменено.")


@tutor.callback_query(F.data == "noop")
async def cb_noop(cb: CallbackQuery):
    await cb.answer()


# ───────────────────────── расписание ─────────────────────────
def schedule_view(offset: int):
    ensure_lessons()
    start = now().date() + timedelta(days=7 * offset)
    end = start + timedelta(days=7)
    rows = q("""SELECT l.*, st.name FROM lessons l JOIN students st ON st.id = l.student_id
                WHERE l.start >= ? AND l.start < ? ORDER BY l.start""", start.isoformat(), end.isoformat())
    period = f"{start.day} {MONTHS_GEN[start.month - 1]} — {(end - timedelta(days=1)).day} {MONTHS_GEN[(end - timedelta(days=1)).month - 1]}"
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
    nav = [btn("◀️", f"sch:{offset - 1}"), btn("Сегодня", "sch:0"), btn("▶️", f"sch:{offset + 1}")]
    buttons.append(nav)
    return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=buttons)


@tutor.callback_query(F.data.startswith("sch:"))
async def cb_schedule(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    text, markup = schedule_view(int(cb.data[4:]))
    await edit(cb, text, markup)


def lesson_view(lid: int):
    l = get_lesson(lid)
    if not l:
        return "Занятие не найдено — возможно, оно удалено.", None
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


@tutor.callback_query(F.data.startswith("les:"))
async def cb_lesson(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    text, markup = lesson_view(int(cb.data[4:]))
    await edit(cb, text, markup)


@tutor.callback_query(F.data.startswith("lx:"))
async def cb_lesson_toggle(cb: CallbackQuery):
    lid = int(cb.data[3:])
    l = get_lesson(lid)
    if not l:
        return await cb.answer("Занятие не найдено", show_alert=True)
    new = "planned" if l["status"] == "cancelled" else "cancelled"
    ex("UPDATE lessons SET status = ? WHERE id = ?", new, lid)
    d = to_dt(l["start"])
    if d > now():
        when = f"{fdate(d)}, {d:%H:%M}"
        if new == "cancelled":
            await notify_student(lid, f"❌ Занятие <b>{when}</b> отменено.")
        else:
            await notify_student(lid, f"✅ Занятие <b>{when}</b> снова в расписании.")
    text, markup = lesson_view(lid)
    await edit(cb, text, markup)


@tutor.callback_query(F.data.startswith("ldel:"))
async def cb_lesson_del(cb: CallbackQuery):
    lid = int(cb.data[5:])
    l = get_lesson(lid)
    if not l:
        return await cb.answer("Занятие не найдено", show_alert=True)
    hint = ""
    if l["slot_id"]:
        hint = "\n\nЭто занятие из постоянного расписания — удалится только эта дата, остальные недели останутся."
    await edit(cb, f"Удалить занятие <b>{esc(l['name'])}</b>, {fdate(to_dt(l['start']))} в {to_dt(l['start']):%H:%M}?\n"
                   f"Оно пропадёт из расписания и статистики. Если занятие просто не состоялось, лучше отметить «Не было».{hint}",
               kb([btn("🗑 Да, удалить", f"ldel!:{lid}"), btn("Назад", f"les:{lid}")]))


@tutor.callback_query(F.data.startswith("ldel!:"))
async def cb_lesson_del_ok(cb: CallbackQuery):
    lid = int(cb.data[6:])
    l = get_lesson(lid)
    if l and l["status"] == "planned" and to_dt(l["start"]) > now():
        d = to_dt(l["start"])
        await notify_student(lid, f"❌ Занятие <b>{fdate(d)}, {d:%H:%M}</b> отменено.")
    ex("DELETE FROM lessons WHERE id = ?", lid)
    text, markup = schedule_view(0)
    await edit(cb, "🗑 Занятие удалено.\n\n" + text, markup)


@tutor.callback_query(F.data.startswith("lpr:"))
async def cb_lesson_price(cb: CallbackQuery, state: FSMContext):
    lid = int(cb.data[4:])
    await state.set_state(LessonPrice.value)
    await state.update_data(lesson_id=lid)
    await edit(cb, "Введите цену этого занятия в рублях, например <code>1500</code>.\n"
                   "<i>Изменится только это занятие. Цену для всех занятий ученика меняют в его карточке.</i>",
               kb([btn("✖️ Отмена", f"les:{lid}")]))


@tutor.message(LessonPrice.value)
async def st_lesson_price(m: Message, state: FSMContext):
    price = parse_int(m.text)
    if price is None:
        return await m.answer("Нужно число, например <code>1500</code>.")
    lid = (await state.get_data())["lesson_id"]
    await state.clear()
    ex("UPDATE lessons SET price = ? WHERE id = ?", price, lid)
    text, markup = lesson_view(lid)
    await m.answer("✅ Цена изменена.\n\n" + text, reply_markup=markup)


@tutor.callback_query(F.data.startswith("lmv:"))
async def cb_lesson_move(cb: CallbackQuery, state: FSMContext):
    lid = int(cb.data[4:])
    l = get_lesson(lid)
    if not l:
        return await cb.answer("Занятие не найдено", show_alert=True)
    await state.set_state(LessonFlow.date)
    await state.update_data(mode="move", lesson_id=lid, student_id=l["student_id"])
    d = to_dt(l["start"])
    await edit(cb, f"<b>Перенос занятия</b> — {esc(l['name'])}, {fdate(d)} в {d:%H:%M}\n\n"
                   "Выберите новую дату или напишите её, например <code>15.12</code>.",
               dates_kb(f"les:{lid}"))


# ───────────────────────── добавление занятия ─────────────────────────
@tutor.callback_query(F.data.startswith("al:"))
async def cb_add_lesson_student(cb: CallbackQuery, state: FSMContext):
    sid = int(cb.data[3:])
    st = active_student(sid)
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


@tutor.callback_query(LessonFlow.date, F.data.startswith("d:"))
async def cb_pick_date(cb: CallbackQuery, state: FSMContext):
    await ask_time(cb.message, state, date.fromisoformat(cb.data[2:]), cb)


@tutor.message(LessonFlow.date)
async def st_pick_date(m: Message, state: FSMContext):
    d = parse_date(m.text)
    if not d:
        return await m.answer("Не понял дату. Напишите в формате <code>15.12</code> или выберите кнопкой выше.")
    await ask_time(m, state, d)


@tutor.message(LessonFlow.time)
async def st_pick_time(m: Message, state: FSMContext):
    tm = parse_time(m.text)
    if not tm:
        return await m.answer("Не понял время. Напишите, например, <code>18:30</code>.")
    data = await state.get_data()
    await state.clear()
    start = f"{data['date']} {tm}"
    st = q1("SELECT * FROM students WHERE id = ?", data["student_id"])
    d = to_dt(start)
    when = f"{fdate(d)}, {d:%H:%M}"

    if data["mode"] == "move":
        lid = data["lesson_id"]
        old = get_lesson(lid)
        if not old:
            return await m.answer("Занятие не найдено — возможно, оно удалено.")
        old_d = to_dt(old["start"])
        ex("UPDATE lessons SET start = ?, status = 'planned', reminded = 0 WHERE id = ?", start, lid)
        if d > now() or old_d > now():
            await notify_student(lid, f"🔁 Занятие перенесено\nбыло: <s>{fdate(old_d)}, {old_d:%H:%M}</s>\nстало: <b>{when}</b>")
        warn = conflict_warning(start, old["duration"], lid)
        text, markup = lesson_view(lid)
        return await m.answer(f"✅ Перенесено на {when}.{warn}\n\n{text}", reply_markup=markup)

    if not st or st["archived"]:
        return await m.answer("Ученик удалён — занятие не добавлено.")
    lid = ex("INSERT INTO lessons(student_id, start, duration, price) VALUES(?, ?, ?, ?)",
             st["id"], start, st["duration"], st["price"])
    if d > now():
        await notify_student(lid, f"🗓 Новое занятие: <b>{when}</b>")
    warn = conflict_warning(start, st["duration"], lid)
    text, markup = lesson_view(lid)
    await m.answer(f"✅ Занятие добавлено.{warn}\n\n{text}", reply_markup=markup)


def conflict_warning(start: str, duration: int, lid: int) -> str:
    c = conflicts(start, duration, lid)
    if not c:
        return ""
    names = ", ".join(f"{esc(r['name'])} ({flesson_time(r['start'], r['duration'])})" for r in c)
    return f"\n⚠️ В это время уже есть занятие: {names}."


# ───────────────────────── ученики ─────────────────────────
def students_view():
    students = q("SELECT * FROM students WHERE archived = 0 ORDER BY name COLLATE NOCASE")
    if not students:
        text = "👥 <b>Ученики</b>\n\nПока никого нет. Добавьте первого ученика — я выдам ссылку-приглашение для него."
    else:
        text = f"👥 <b>Ученики</b> ({len(students)})\n\n🔗 — подключён к боту и получает напоминания"
    rows = [[btn(("🔗 " if s["chat_id"] else "") + f"{s['name']} · {money(s['price'])}", f"st:{s['id']}")] for s in students]
    rows.append([btn("➕ Новый ученик", "stnew")])
    return text, InlineKeyboardMarkup(inline_keyboard=rows)


def student_view(sid: int):
    st = q1("SELECT * FROM students WHERE id = ?", sid)
    if not st or st["archived"]:
        return "Ученик не найден.", None
    ensure_lessons()
    slots = q("SELECT * FROM slots WHERE student_id = ? ORDER BY weekday, tm", sid)
    upcoming = q("""SELECT * FROM lessons WHERE student_id = ? AND status = 'planned' AND start > ?
                    ORDER BY start LIMIT 3""", sid, now().strftime(FMT))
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


@tutor.callback_query(F.data == "stl")
async def cb_students(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    text, markup = students_view()
    await edit(cb, text, markup)


@tutor.callback_query(F.data.startswith("st:"))
async def cb_student(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    text, markup = student_view(int(cb.data[3:]))
    await edit(cb, text, markup)


@tutor.callback_query(F.data == "stnew")
async def cb_new_student(cb: CallbackQuery, state: FSMContext):
    await state.set_state(NewStudent.name)
    await edit(cb, "<b>Новый ученик</b> · шаг 1 из 3\n\nКак зовут ученика? Это имя увидите вы, и с ним бот будет обращаться к ученику.",
               CANCEL_KB)


@tutor.message(NewStudent.name)
async def st_new_name(m: Message, state: FSMContext):
    name = (m.text or "").strip()
    if not name or len(name) > 60:
        return await m.answer("Напишите имя текстом (до 60 символов).")
    await state.update_data(name=name)
    await state.set_state(NewStudent.price)
    await m.answer(f"<b>{esc(name)}</b> · шаг 2 из 3\n\nСколько стоит одно занятие? Напишите сумму в рублях, например <code>1500</code>.",
                   reply_markup=CANCEL_KB)


@tutor.message(NewStudent.price)
async def st_new_price(m: Message, state: FSMContext):
    price = parse_int(m.text)
    if price is None:
        return await m.answer("Нужно число, например <code>1500</code>.")
    await state.update_data(price=price)
    await state.set_state(NewStudent.duration)
    await m.answer("Шаг 3 из 3\n\nСколько длится занятие? Выберите или напишите число минут.",
                   reply_markup=kb([btn("40 мин", "dur:40"), btn("45 мин", "dur:45"), btn("60 мин", "dur:60")],
                                   [btn("✖️ Отмена", "cancel")]))


async def finish_new_student(target: Message, state: FSMContext, duration: int):
    data = await state.get_data()
    await state.clear()
    code = new_code()
    sid = ex("INSERT INTO students(name, price, duration, code) VALUES(?, ?, ?, ?)",
             data["name"], data["price"], duration, code)
    link = f"https://t.me/{(await bot.me()).username}?start=s_{code}"
    await target.answer(
        f"✅ Ученик <b>{esc(data['name'])}</b> добавлен.\n\n"
        f"Перешлите ему эту ссылку:\n{link}\n\n"
        "После перехода он закрепится за вами и будет получать напоминания за час до занятия.\n\n"
        "Теперь добавьте постоянное расписание — и занятия будут появляться автоматически каждую неделю.",
        reply_markup=kb([btn("🗓 Добавить постоянное расписание", f"ssa:{sid}")],
                        [btn("👤 Карточка ученика", f"st:{sid}")]),
        disable_web_page_preview=True)


@tutor.callback_query(NewStudent.duration, F.data.startswith("dur:"))
async def cb_new_duration(cb: CallbackQuery, state: FSMContext):
    await cb.answer()
    await cb.message.edit_reply_markup(reply_markup=None)
    await finish_new_student(cb.message, state, int(cb.data[4:]))


@tutor.message(NewStudent.duration)
async def st_new_duration(m: Message, state: FSMContext):
    dur = parse_int(m.text)
    if not dur or dur > 600:
        return await m.answer("Напишите длительность в минутах, например <code>60</code>.")
    await finish_new_student(m, state, dur)


FIELD_PROMPTS = {
    "name": "Напишите новое имя ученика.",
    "price": "Напишите новую цену занятия в рублях, например <code>1500</code>.\n"
             "<i>Она применится ко всем будущим занятиям. Прошедшие останутся по старой цене.</i>",
    "duration": "Напишите длительность занятия в минутах, например <code>60</code>.\n"
                "<i>Применится ко всем будущим занятиям.</i>",
}


@tutor.callback_query(F.data.startswith("se:"))
async def cb_edit_student(cb: CallbackQuery, state: FSMContext):
    _, sid, field = cb.data.split(":")
    if not active_student(int(sid)):
        return await cb.answer("Ученик удалён", show_alert=True)
    await state.set_state(EditStudent.value)
    await state.update_data(student_id=int(sid), field=field)
    await edit(cb, FIELD_PROMPTS[field], kb([btn("✖️ Отмена", f"st:{sid}")]))


@tutor.message(EditStudent.value)
async def st_edit_student(m: Message, state: FSMContext):
    data = await state.get_data()
    sid, field = data["student_id"], data["field"]
    nw = now().strftime(FMT)
    if field == "name":
        val = (m.text or "").strip()
        if not val or len(val) > 60:
            return await m.answer("Напишите имя текстом (до 60 символов).")
        ex("UPDATE students SET name = ? WHERE id = ?", val, sid)
    else:
        val = parse_int(m.text)
        if not val or (field == "duration" and val > 600):
            return await m.answer("Нужно число, например <code>60</code>.")
        ex(f"UPDATE students SET {field} = ? WHERE id = ?", val, sid)
        ex(f"UPDATE lessons SET {field} = ? WHERE student_id = ? AND start > ? AND status = 'planned'", val, sid, nw)
    await state.clear()
    text, markup = student_view(sid)
    await m.answer("✅ Сохранено.\n\n" + text, reply_markup=markup)


@tutor.callback_query(F.data.startswith("sinv:"))
async def cb_invite(cb: CallbackQuery):
    sid = int(cb.data[5:])
    st = active_student(sid)
    if not st:
        return await cb.answer("Ученик удалён — ссылка больше не работает", show_alert=True)
    link = f"https://t.me/{(await bot.me()).username}?start=s_{st['code']}"
    status = ("🔗 Ученик уже подключён. Если он сменил аккаунт или хотите подключить другой — "
              "создайте новую ссылку, старая перестанет работать.") if st["chat_id"] else \
        "Перешлите ссылку ученику — после перехода он будет получать напоминания."
    await edit(cb, f"<b>Ссылка для {esc(st['name'])}</b>\n\n{link}\n\n{status}",
               kb([btn("♻️ Создать новую ссылку", f"sinvnew:{sid}")], [btn("◀️ Назад", f"st:{sid}")]))


@tutor.callback_query(F.data.startswith("sinvnew:"))
async def cb_invite_new(cb: CallbackQuery):
    sid = int(cb.data[8:])
    if not active_student(sid):
        return await cb.answer("Ученик удалён", show_alert=True)
    ex("UPDATE students SET code = ?, chat_id = NULL WHERE id = ?", new_code(), sid)
    cb.data = f"sinv:{sid}"
    await cb_invite(cb)


@tutor.callback_query(F.data.startswith("sdel:"))
async def cb_student_del(cb: CallbackQuery):
    sid = int(cb.data[5:])
    st = active_student(sid)
    if not st:
        return await cb.answer("Ученик уже удалён", show_alert=True)
    await edit(cb, f"Удалить ученика <b>{esc(st['name'])}</b>?\n\n"
                   "Будущие занятия и постоянное расписание удалятся, напоминания прекратятся. "
                   "Прошедшие занятия останутся в статистике.",
               kb([btn("🗑 Да, удалить", f"sdel!:{sid}"), btn("Назад", f"st:{sid}")]))


@tutor.callback_query(F.data.startswith("sdel!:"))
async def cb_student_del_ok(cb: CallbackQuery):
    sid = int(cb.data[6:])
    ex("UPDATE students SET archived = 1, code = NULL WHERE id = ?", sid)
    ex("DELETE FROM lessons WHERE student_id = ? AND start > ? AND status = 'planned'", sid, now().strftime(FMT))
    ex("DELETE FROM slots WHERE student_id = ?", sid)
    text, markup = students_view()
    await edit(cb, "🗑 Ученик удалён.\n\n" + text, markup)


# ───────────────────────── постоянное расписание ─────────────────────────
def slots_view(sid: int):
    st = q1("SELECT * FROM students WHERE id = ?", sid)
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


@tutor.callback_query(F.data.startswith("sts:"))
async def cb_slots(cb: CallbackQuery, state: FSMContext):
    await state.clear()
    if not active_student(int(cb.data[4:])):
        return await cb.answer("Ученик удалён", show_alert=True)
    text, markup = slots_view(int(cb.data[4:]))
    await edit(cb, text, markup)


@tutor.callback_query(F.data.startswith("ssa:"))
async def cb_slot_add(cb: CallbackQuery, state: FSMContext):
    sid = int(cb.data[4:])
    if not active_student(sid):
        return await cb.answer("Ученик удалён", show_alert=True)
    await state.set_state(SlotAdd.weekday)
    await state.update_data(student_id=sid)
    days = [btn(WD_CAP[i], f"sw:{i}") for i in range(7)]
    await edit(cb, "В какой день недели проходит занятие?",
               kb(days[:4], days[4:], [btn("✖️ Отмена", f"sts:{sid}")]))


@tutor.callback_query(SlotAdd.weekday, F.data.startswith("sw:"))
async def cb_slot_weekday(cb: CallbackQuery, state: FSMContext):
    wd = int(cb.data[3:])
    await state.update_data(weekday=wd)
    await state.set_state(SlotAdd.time)
    sid = (await state.get_data())["student_id"]
    await edit(cb, f"По {WD_PLURAL[wd]} — во сколько? Напишите время, например <code>18:30</code>.",
               kb([btn("✖️ Отмена", f"sts:{sid}")]))


@tutor.message(SlotAdd.time)
async def st_slot_time(m: Message, state: FSMContext):
    tm = parse_time(m.text)
    if not tm:
        return await m.answer("Не понял время. Напишите, например, <code>18:30</code>.")
    data = await state.get_data()
    await state.clear()
    sid, wd = data["student_id"], data["weekday"]
    n = now()
    since = n.date()
    if wd == n.weekday() and tm <= n.strftime("%H:%M"):
        since += timedelta(days=1)  # сегодняшнее время уже прошло
    ex("INSERT INTO slots(student_id, weekday, tm, since) VALUES(?, ?, ?, ?)", sid, wd, tm, since.isoformat())
    ensure_lessons()
    st = q1("SELECT * FROM students WHERE id = ?", sid)
    warn = ""
    nxt = q1("SELECT * FROM lessons WHERE student_id = ? AND start > ? ORDER BY start LIMIT 1", sid, n.strftime(FMT))
    if nxt:
        warn = conflict_warning(nxt["start"], nxt["duration"], nxt["id"])
    text, markup = slots_view(sid)
    await m.answer(f"✅ Добавлено: {esc(st['name'])} по {WD_PLURAL[wd]} в {tm}.{warn}\n\n{text}", reply_markup=markup)


@tutor.callback_query(F.data.startswith("ssd:"))
async def cb_slot_del(cb: CallbackQuery):
    slot_id = int(cb.data[4:])
    sl = q1("SELECT * FROM slots WHERE id = ?", slot_id)
    if not sl:
        return await cb.answer("Уже удалено")
    ex("DELETE FROM lessons WHERE slot_id = ? AND start > ? AND status = 'planned'", slot_id, now().strftime(FMT))
    ex("DELETE FROM slots WHERE id = ?", slot_id)
    text, markup = slots_view(sl["student_id"])
    await edit(cb, f"Убрано: {WD_CAP[sl['weekday']]} {sl['tm']}. Будущие занятия в этот день удалены.\n\n" + text, markup)


# ───────────────────────── статистика ─────────────────────────
async def send_stats(chat_id: int, y: int, m: int, nav: bool, header: str = ""):
    msgs = build_stats(y, m)
    if header:
        msgs[0] = header + "\n\n" + msgs[0]
    py, pm = (y, m - 1) if m > 1 else (y - 1, 12)
    ny, nm = (y, m + 1) if m < 12 else (y + 1, 1)
    markup = kb([btn(f"◀️ {MONTHS_NOM[pm - 1].capitalize()}", f"stat:{py}-{pm}"),
                 btn(f"{MONTHS_NOM[nm - 1].capitalize()} ▶️", f"stat:{ny}-{nm}")]) if nav else None
    for i, text in enumerate(msgs):
        await bot.send_message(chat_id, text, reply_markup=markup if i == len(msgs) - 1 else None)


@tutor.callback_query(F.data.startswith("stat:"))
async def cb_stats(cb: CallbackQuery):
    y, m = map(int, cb.data[5:].split("-"))
    await cb.answer()
    await send_stats(cb.message.chat.id, y, m, nav=True)


# ───────────────────────── настройки ─────────────────────────
def settings_view():
    ev = get_setting("evening_time", "21:00")
    text = ("⚙️ <b>Настройки</b>\n\n"
            f"🌙 Вечерняя сверка занятий: <b>{ev}</b>\n"
            f"🔔 Напоминания ученикам: в {MORNING_REMINDER} в день занятия и за {REMIND_BEFORE_MIN} мин до начала\n"
            f"📊 Статистика: 1-го числа в {MONTHLY_REPORT_HOUR}:00\n"
            f"🕐 Часовой пояс: {TZ.key}")
    return text, kb([btn("🌙 Изменить время сверки", "setev")])


@tutor.callback_query(F.data == "setev")
async def cb_set_evening(cb: CallbackQuery, state: FSMContext):
    await state.set_state(EveningTime.value)
    await edit(cb, "Во сколько присылать вечернюю сверку? Выберите или напишите время, например <code>21:30</code>.",
               kb([btn("20:00", "setev:20:00"), btn("21:00", "setev:21:00"), btn("22:00", "setev:22:00")],
                  [btn("✖️ Отмена", "cancel")]))


async def save_evening(state: FSMContext, tm: str):
    await state.clear()
    set_setting("evening_time", tm)
    if tm > now().strftime("%H:%M"):
        set_setting("evening_sent", "")  # чтобы сверка пришла уже сегодня в новое время


@tutor.callback_query(EveningTime.value, F.data.startswith("setev:"))
async def cb_set_evening_val(cb: CallbackQuery, state: FSMContext):
    await save_evening(state, cb.data[6:])
    text, markup = settings_view()
    await edit(cb, "✅ Сохранено.\n\n" + text, markup)


@tutor.message(EveningTime.value)
async def st_set_evening(m: Message, state: FSMContext):
    tm = parse_time(m.text)
    if not tm:
        return await m.answer("Не понял время. Напишите, например, <code>21:30</code>.")
    await save_evening(state, tm)
    text, markup = settings_view()
    await m.answer("✅ Сохранено.\n\n" + text, reply_markup=markup)


# ───────────────────────── вечерняя сверка ─────────────────────────
def evening_view(day: str, done: bool = False):
    rows = q("""SELECT l.*, st.name FROM lessons l JOIN students st ON st.id = l.student_id
                WHERE substr(l.start, 1, 10) = ? ORDER BY l.start""", day)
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


@tutor.callback_query(F.data.startswith("ev:"))
async def cb_evening_toggle(cb: CallbackQuery):
    lid = int(cb.data[3:])
    l = get_lesson(lid)
    if not l:
        return await cb.answer("Занятие удалено", show_alert=True)
    ex("UPDATE lessons SET status = ? WHERE id = ?", "planned" if l["status"] == "cancelled" else "cancelled", lid)
    text, markup = evening_view(l["start"][:10])
    await edit(cb, text, markup)


@tutor.callback_query(F.data.startswith("evok:"))
async def cb_evening_ok(cb: CallbackQuery):
    text, markup = evening_view(cb.data[5:], done=True)
    await edit(cb, text, markup)


@tutor.callback_query(F.data.startswith("evedit:"))
async def cb_evening_edit(cb: CallbackQuery):
    text, markup = evening_view(cb.data[7:])
    await edit(cb, text, markup)


@tutor.callback_query()
async def cb_stale(cb: CallbackQuery, state: FSMContext):
    """Кнопка из незавершённого диалога (например, после перезапуска бота) — иначе она «крутится» вечно."""
    await state.clear()
    await cb.answer("Эта кнопка устарела — начните заново из меню.", show_alert=True)


# ───────────────────────── ученик ─────────────────────────
@student_r.message(F.text == BTN_MY)
async def student_my(m: Message):
    if m.from_user.id == TUTOR_ID:
        # У репетитора могла остаться клавиатура ученика (после перехода по ссылке ученика).
        return await m.answer("Вы преподаватель — вот ваше меню 👇", reply_markup=TUTOR_MENU)
    students = q("SELECT * FROM students WHERE chat_id = ? AND archived = 0", m.from_user.id)
    if not students:
        return await m.answer("Вы не подключены к расписанию. Попросите у преподавателя ссылку-приглашение.")
    ensure_lessons()
    parts = []
    for st in students:
        rows = q("""SELECT * FROM lessons WHERE student_id = ? AND status = 'planned' AND start > ?
                    ORDER BY start LIMIT 10""", st["id"], now().strftime(FMT))
        head = f"📅 <b>Ближайшие занятия</b>" + (f" — {esc(st['name'])}" if len(students) > 1 else "")
        if rows:
            body = "\n".join(f"• {fdate(to_dt(r['start'])).capitalize()}, {flesson_time(r['start'], r['duration'])}" for r in rows)
        else:
            body = "Запланированных занятий пока нет."
        parts.append(f"{head}\n\n{body}")
    await m.answer("\n\n".join(parts) + "\n\n<i>В день занятия напомню утром в 9:00 и за час до начала.</i>")


@student_r.message()
async def fallback(m: Message):
    if m.from_user.id == TUTOR_ID:
        await m.answer("Выберите действие в меню ниже 👇", reply_markup=TUTOR_MENU)
    elif q1("SELECT 1 FROM students WHERE chat_id = ? AND archived = 0", m.from_user.id):
        await m.answer(f"Я умею показывать расписание — кнопка «{BTN_MY}». "
                       "По остальным вопросам напишите преподавателю напрямую.", reply_markup=STUDENT_MENU)
    else:
        await m.answer("Чтобы подключиться, перейдите по ссылке-приглашению от вашего преподавателя.")


# ───────────────────────── фоновые задачи ─────────────────────────
async def send_reminders():
    n = now()
    rows = q("""SELECT l.*, st.chat_id FROM lessons l JOIN students st ON st.id = l.student_id
                WHERE l.status = 'planned' AND l.reminded = 0 AND l.start > ? AND l.start <= ?""",
             n.strftime(FMT), (n + timedelta(minutes=REMIND_BEFORE_MIN)).strftime(FMT))
    for r in rows:
        ex("UPDATE lessons SET reminded = 1 WHERE id = ?", r["id"])
        if not r["chat_id"]:
            continue
        mins = int((to_dt(r["start"]) - n).total_seconds() // 60)
        when = "через час" if mins >= REMIND_BEFORE_MIN - 5 else f"через {mins} {plural(mins, 'минуту', 'минуты', 'минут')}"
        await safe_send(r["chat_id"], f"🔔 Напоминание: {when} занятие — сегодня в <b>{to_dt(r['start']):%H:%M}</b>.",
                        reply_markup=STUDENT_MENU)


async def send_morning():
    """В 9:00 — ученикам список сегодняшних занятий.

    Занятия, до которых меньше часа+ (т.е. раньше ~10:00), пропускаем:
    по ним и так придёт напоминание за час, дублировать не нужно.
    """
    n = now()
    today = n.date().isoformat()
    if n.strftime("%H:%M") < MORNING_REMINDER or n.hour >= 12 or get_setting("morning_sent") == today:
        return
    set_setting("morning_sent", today)

    # Репетитору — сводка на день (если занятия есть).
    day = q("""SELECT l.*, st.name FROM lessons l JOIN students st ON st.id = l.student_id
               WHERE l.status = 'planned' AND substr(l.start, 1, 10) = ? ORDER BY l.start""", today)
    if TUTOR_ID and day:
        lines = [f"☀️ <b>Доброе утро! Сегодня {lessons_word(len(day))}</b>\n"]
        lines += [f"• {flesson_time(r['start'], r['duration'])} — {esc(r['name'])}" for r in day]
        lines.append(f"\n💰 Итого за день: {money(sum(r['price'] for r in day))}")
        await safe_send(TUTOR_ID, "\n".join(lines), reply_markup=kb([btn("📅 Открыть расписание", "sch:0")]))

    rows = q("""SELECT l.*, st.chat_id FROM lessons l JOIN students st ON st.id = l.student_id
                WHERE l.status = 'planned' AND st.chat_id IS NOT NULL AND st.archived = 0
                  AND substr(l.start, 1, 10) = ? AND l.start > ? ORDER BY l.start""",
             today, (n + timedelta(minutes=REMIND_BEFORE_MIN)).strftime(FMT))
    by_chat: dict[int, list] = {}
    for r in rows:
        by_chat.setdefault(r["chat_id"], []).append(r)
    for chat_id, lessons in by_chat.items():
        if len(lessons) == 1:
            text = f"☀️ Доброе утро! Сегодня занятие в <b>{to_dt(lessons[0]['start']):%H:%M}</b>."
        else:
            times = ", ".join(f"<b>{to_dt(r['start']):%H:%M}</b>" for r in lessons)
            text = f"☀️ Доброе утро! Сегодня занятия в {times}."
        await safe_send(chat_id, text + "\nЗа час до начала напомню ещё раз.", reply_markup=STUDENT_MENU)


async def send_evening():
    n = now()
    today = n.date().isoformat()
    if n.strftime("%H:%M") < get_setting("evening_time", "21:00") or get_setting("evening_sent") == today:
        return
    set_setting("evening_sent", today)
    if not q1("SELECT 1 FROM lessons WHERE substr(start, 1, 10) = ?", today):
        return
    text, markup = evening_view(today)
    await safe_send(TUTOR_ID, text, reply_markup=markup)


async def send_monthly():
    n = now()
    key = f"{n.year}-{n.month}"
    if n.day != 1 or n.hour < MONTHLY_REPORT_HOUR or get_setting("monthly_sent") == key:
        return
    set_setting("monthly_sent", key)
    y, m = (n.year, n.month - 1) if n.month > 1 else (n.year - 1, 12)
    await send_stats(TUTOR_ID, y, m, nav=True, header=f"🗓 Месяц закончился — вот итоги.")


async def scheduler():
    while True:
        for job in (ensure_lessons, send_morning, send_reminders, send_evening, send_monthly):
            try:
                res = job()
                if asyncio.iscoroutine(res):
                    await res
            except Exception:
                log.exception("Ошибка в фоновой задаче %s", job.__name__)
        await asyncio.sleep(30)


# ───────────────────────── запуск ─────────────────────────
async def main():
    global bot
    if not TOKEN:
        raise SystemExit("Не задан BOT_TOKEN")
    bot = Bot(TOKEN, default=DefaultBotProperties(parse_mode="HTML"))
    dp = Dispatcher()
    dp.include_routers(common, tutor, student_r)
    if not TUTOR_ID:
        log.warning("TUTOR_ID не задан: напишите боту /start, чтобы узнать свой ID")
    else:
        # Чиним старые случаи, когда репетитор сама перешла по ссылке ученика.
        fixed = db.execute("UPDATE students SET chat_id = NULL WHERE chat_id = ?", (TUTOR_ID,)).rowcount
        db.commit()
        if fixed:
            log.info("Отвязан аккаунт репетитора от учеников: %s", fixed)
    # Ждём, пока Telegram станет доступен, вместо падения на первом таймауте.
    delay = 5
    while True:
        try:
            await bot.delete_webhook(drop_pending_updates=False)
            break
        except Exception as e:
            log.warning("Нет связи с Telegram (%s), повтор через %s c", e, delay)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 60)
    asyncio.create_task(scheduler())
    log.info("Бот запущен, база: %s", DATA_DIR / "tutor.db")
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
