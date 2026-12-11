"""Админка: доступ, сводка, карточка, блокировка, сообщение и рассылка."""
import asyncio

import db
import scheduler
from conftest import ADMIN, make_lesson, make_student, make_tutor
from tg import BTN_MY, BTN_STUDENTS

A, B, KID = 1, 2, 9


def test_admin_only_for_admin_ids(h):
    make_tutor(A, "Анна")
    h.msg(A, "/admin")
    assert not any("Админка" in t for t in h.to(A))
    h.cb(A, "adm:list:0")
    assert not any("Репетиторы" in t for t in h.to(A))
    h.cb(A, "adm:blk!:1")
    assert db.q1("SELECT blocked FROM tutors WHERE tg_id = ?", A)["blocked"] == 0


def test_summary_and_card(h):
    a, b = make_tutor(A, "Анна"), make_tutor(B, "Борис")
    sid = make_student(a, "Илина", chat_id=KID)
    make_student(b, "Пётр")
    make_lesson(a, sid, "2026-12-13 18:00")  # вчера — проведено
    make_lesson(a, sid, "2026-12-20 18:00")
    h.msg(A, BTN_STUDENTS)  # Анна заходила — попадёт в «заходили за 7 дней»

    h.msg(ADMIN, "/admin")
    text = h.to(ADMIN)[-1]
    assert "Репетиторов: <b>2</b>" in text
    assert "Заходили за 7 дней: 1" in text
    assert "Учеников: <b>2</b> (подключены к боту: 1)" in text
    assert "проведено: 1" in text and "1 000 ₽" in text

    h.cb(ADMIN, "adm:list:0")
    assert "Анна" in str(h.last_markup(ADMIN)) and "Борис" in str(h.last_markup(ADMIN))
    h.cb(ADMIN, f"adm:t:{a['id']}")
    card = h.to(ADMIN)[-1]
    assert "Анна" in card and "Учеников: 1 (подключены: 1)" in card and "Заходил: сегодня" in card


def test_block_and_unblock(h):
    a = make_tutor(A, "Анна")
    sid = make_student(a, "Илина", chat_id=KID)
    make_lesson(a, sid, "2026-12-14 10:00")  # через 30 минут по Москве

    h.cb(ADMIN, f"adm:blk:{a['id']}")
    h.cb(ADMIN, f"adm:blk!:{a['id']}")
    assert db.q1("SELECT blocked FROM tutors WHERE id = ?", a["id"])["blocked"] == 1

    h.clear()
    h.msg(A, BTN_STUDENTS)
    assert any("заблокирован" in t for t in h.to(A))
    assert not any("Ученики" in t for t in h.to(A))
    asyncio.run(scheduler.tick())
    assert h.to(KID) == []  # напоминаний ученикам заблокированного нет

    h.cb(ADMIN, f"adm:unblk:{a['id']}")
    h.clear()
    h.msg(A, BTN_STUDENTS)
    assert any("Ученики" in t for t in h.to(A))


def test_blocked_tutor_can_still_be_a_student(h):
    a, b = make_tutor(A, "Анна"), make_tutor(B, "Борис")
    make_lesson(a, make_student(a, "Борис-ученик", chat_id=B), "2026-12-16 18:00")
    db.ex("UPDATE tutors SET blocked = 1 WHERE id = ?", b["id"])
    h.msg(B, BTN_MY)
    assert "у Анна" in h.to(B)[-1]


def test_direct_message(h):
    a = make_tutor(A, "Анна")
    h.cb(ADMIN, f"adm:msg:{a['id']}")
    h.msg(ADMIN, "Привет! Как вам бот?")
    assert any("администратора" in t and "Как вам бот?" in t for t in h.to(A))
    assert "Доставлено" in h.to(ADMIN)[-1]


def test_broadcast_skips_blocked(h):
    make_tutor(A, "Анна")
    b = make_tutor(B, "Борис")
    make_tutor(3, "Вера")
    db.ex("UPDATE tutors SET blocked = 1 WHERE id = ?", b["id"])

    h.cb(ADMIN, "adm:bc")
    h.msg(ADMIN, "Новая функция: статистика")
    assert "Отправить (2)" in str(h.last_markup(ADMIN))
    assert h.to(A) == []  # до подтверждения ничего не ушло
    h.cb(ADMIN, "adm:bc!")
    assert any("Новая функция" in t for t in h.to(A))
    assert any("Новая функция" in t for t in h.to(3))
    assert h.to(B) == []
    assert "доставлено 2" in h.to(ADMIN)[-1]
