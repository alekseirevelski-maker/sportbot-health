# -*- coding: utf-8 -*-
"""«Написать спортсмену» для врача: прямая ссылка + релей «Через бота».

Раньше прямая ссылка всегда была tg://user?id=, которая не открывается, если
у спортсмена скрыт номер телефона и нет общей переписки с врачом (случай
Цуркану). Если у спортсмена есть публичный username — ведём на
https://t.me/<username>: это открывает обычную личку. Релей «Через бота»
остаётся запасным (работает, пока спортсмен не заблокировал бота)."""
import asyncio
from types import SimpleNamespace

from contact_ui import contact_row
from handlers_admin import AdminMixin


class _FakeQ:
    def __init__(self, data, user_id=777):
        self.data = data
        self.from_user = SimpleNamespace(id=user_id)
        self.markups = []

    async def answer(self, *a, **k):
        pass

    async def edit_message_text(self, text, **kw):
        self.markups.append(kw.get("reply_markup"))


def _update(q):
    return SimpleNamespace(callback_query=q,
                           effective_user=SimpleNamespace(id=q.from_user.id),
                           message=None)


class _Db:
    def get_athletes_with_complaints(self, days):
        return [{"id": 100, "telegram_id": 5122265515, "full_name": "Цуркану Габриелла",
                 "team": "ЧБК", "survey_date": "2026-10-19", "complaints": "болит колено"}]


class _Bot(AdminMixin):
    """Mixin настоящий, Telegram — фейк; kb возвращает rows как есть."""

    def __init__(self):
        self.db = _Db()

    def _is_full_access(self, uid):
        return True

    def kb(self, rows):
        return rows


# ---------- хелпер ----------

def test_contact_row_has_relay_button():
    row = contact_row({"id": 100, "telegram_id": 5122265515, "full_name": "Цуркану Габриелла"})
    assert len(row) == 2
    url_btn, relay_btn = row
    assert url_btn.url == "tg://user?id=5122265515"
    assert relay_btn.callback_data == "reply_athlete_100"
    assert "Через бота" in relay_btn.text


def test_contact_row_none_without_ids():
    assert contact_row({"id": 1, "telegram_id": None, "full_name": "X"}) is None
    assert contact_row({"telegram_id": 5, "full_name": "X"}) is None
    assert contact_row(None) is None


def test_contact_row_username_builds_tme_link_and_keeps_relay():
    row = contact_row({"id": 77, "telegram_id": 1745691590,
                       "username": "jiez_ez", "full_name": "Черепанова Виктория"})
    assert len(row) == 2
    url_btn, relay_btn = row
    assert url_btn.url == "https://t.me/jiez_ez"
    assert relay_btn.callback_data == "reply_athlete_77"
    assert "Через бота" in relay_btn.text


def test_contact_row_strips_at_sign_and_spaces_from_username():
    row = contact_row({"id": 7, "telegram_id": 1700001,
                       "username": "  @jiez_ez ", "full_name": "Тест"})
    assert row[0].url == "https://t.me/jiez_ez"


def test_contact_row_blank_username_falls_back_to_tg_deep_link():
    for username in ("", "   ", "@", None):
        row = contact_row({"id": 100, "telegram_id": 5122265515,
                           "username": username, "full_name": "Цуркану Габриелла"})
        assert row[0].url == "tg://user?id=5122265515"
        assert row[1].callback_data == "reply_athlete_100"


# ---------- поверхность: уведомление о консультации ----------

def _consult_bot(athlete):
    """SportHealthBot без конструктора: реальный _first_name/kb, фейковый Telegram."""
    from bot import SportHealthBot
    obj = object.__new__(SportHealthBot)
    obj.db = SimpleNamespace(get_athlete_by_telegram_id=lambda tg_id: athlete)
    obj.state = {"step": None, "data": {
        "consult_complaints": "Зубы болят",
        "consult_date": "2026-12-17",
    }}
    obj.cleared = []
    obj.get_state = lambda uid: obj.state
    obj.clear_state = lambda uid: obj.cleared.append(uid)
    obj._full_access_ids = lambda: [351572247]
    return obj


async def _run_consult(athlete):
    bot = _consult_bot(athlete)
    sent = []

    async def send_message(chat_id, text, **kw):
        sent.append({"chat_id": chat_id, "text": text, **kw})

    ctx = SimpleNamespace(bot=SimpleNamespace(send_message=send_message))
    q = _FakeQ("consult_date_2026-12-17")
    update = SimpleNamespace(callback_query=q,
                             effective_user=SimpleNamespace(id=athlete["telegram_id"]),
                             message=None)
    await bot._save_consultation(update, ctx)
    return sent


def _markup_buttons(markup):
    return [b for row in markup.inline_keyboard for b in row]


def test_consultation_notification_uses_username_link_and_relay():
    athlete = {"id": 77, "telegram_id": 1745691590,
               "full_name": "Черепанова Виктория", "username": "jiez_ez",
               "team": "Славянка ЧКПЗ-2", "age_group": "U18"}
    sent = asyncio.run(_run_consult(athlete))
    assert len(sent) == 1
    assert sent[0]["chat_id"] == 351572247
    btns = _markup_buttons(sent[0]["reply_markup"])
    assert [b.url for b in btns if b.url] == ["https://t.me/jiez_ez"]
    assert [b.callback_data for b in btns if b.callback_data] == ["reply_athlete_77"]


def test_consultation_notification_without_username_keeps_relay():
    athlete = {"id": 100, "telegram_id": 5122265515,
               "full_name": "Цуркану Габриелла", "username": None,
               "team": "Славянка ЧКПЗ-2", "age_group": "U17"}
    sent = asyncio.run(_run_consult(athlete))
    btn = _markup_buttons(sent[0]["reply_markup"])
    assert [b.url for b in btn if b.url] == ["tg://user?id=5122265515"]
    assert [b.callback_data for b in btn if b.callback_data] == ["reply_athlete_100"]


# ---------- поверхность: страница жалоб ----------

class _DbWithUsername(_Db):
    def get_athletes_with_complaints(self, days):
        return [{"id": 77, "telegram_id": 1745691590, "username": "jiez_ez",
                 "full_name": "Черепанова Виктория", "team": "Славянка ЧКПЗ-2",
                 "survey_date": "2026-12-16", "complaints": "Зубы болят"}]


def test_complaints_query_returns_username_for_direct_link(tmp_path):
    """SQL-выборка жалоб обязана нести username — иначе contact_row даст tg://."""
    from database import Database
    db = Database(db_path=str(tmp_path / "compl.db"))
    db.register_athlete(1745691590, "jiez_ez", "Черепанова Виктория", "U18", "Славянка ЧКПЗ-2")
    aid = db.get_athlete_by_telegram_id(1745691590)["id"]
    db.save_survey(aid, {"sleep": 5, "fatigue": 5, "soreness": 5, "complaints": "Зубы болят"})

    rows = db.get_athletes_with_complaints(7)

    row = next(r for r in rows if r["id"] == aid)
    assert row["username"] == "jiez_ez"
    assert contact_row(row)[0].url == "https://t.me/jiez_ez"


def test_complaints_page_uses_username_link_and_keeps_relay():
    bot = _Bot()
    bot.db = _DbWithUsername()
    q = _FakeQ("admin_complaints_page_7")
    asyncio.run(bot.admin_complaints_page(_update(q), None))
    flat = [b for r in q.markups[-1] for b in r]
    assert any(getattr(b, "url", None) == "https://t.me/jiez_ez" for b in flat)
    assert any(getattr(b, "callback_data", None) == "reply_athlete_77" for b in flat)


def test_complaints_page_shows_relay_button():
    bot = _Bot()
    q = _FakeQ("admin_complaints_page_7")
    asyncio.run(bot.admin_complaints_page(_update(q), None))
    rows = q.markups[-1]  # фейковый kb пропускает rows как есть
    flat = [b for r in rows for b in r]
    assert any(getattr(b, "callback_data", None) == "reply_athlete_100" for b in flat)
