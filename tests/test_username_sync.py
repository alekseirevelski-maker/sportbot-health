# -*- coding: utf-8 -*-
"""Синхронизация username из Telegram-профиля.

username в БД пишется только при регистрации и устаревает (Черепанова #77:
в БД NULL, а в Telegram @jiez_ez). Кнопка «💬 Написать» строит прямую ссылку
https://t.me/<username>, поэтому username обновляем при /start и на каждом
callback — как уже делается для first_name.
"""
import asyncio
from collections import defaultdict
from types import SimpleNamespace

from database import Database


def test_set_athlete_username_updates_and_clears(tmp_path):
    db = Database(db_path=str(tmp_path / "u.db"))
    db.register_athlete(333, None, "Черепанова Виктория", "U18", "Славянка ЧКПЗ-2")
    aid = db.get_athlete_by_telegram_id(333)["id"]

    db.set_athlete_username(aid, "jiez_ez")
    assert db.get_athlete_by_id(aid)["username"] == "jiez_ez"

    db.set_athlete_username(aid, None)
    assert db.get_athlete_by_id(aid)["username"] is None


def _start_update(uid, username):
    async def noop(*a, **k):
        pass

    return SimpleNamespace(
        effective_user=SimpleNamespace(id=uid, username=username, first_name=None),
        callback_query=None,
        message=SimpleNamespace(reply_text=noop),
    )


def _make_start_bot(db):
    from bot import SportHealthBot
    obj = object.__new__(SportHealthBot)
    obj.db = db
    shown = []

    async def fake_menu(update, ctx):
        shown.append(True)

    async def noop(*a, **k):
        pass

    obj.show_main_menu = fake_menu
    obj.restore_user_state = noop
    obj._looks_like_name = lambda s: False
    return obj, shown


def test_cmd_start_syncs_username_from_telegram(tmp_path):
    db = Database(db_path=str(tmp_path / "start.db"))
    db.register_athlete(333, "old_nick", "Черепанова Виктория", "U18", "Славянка ЧКПЗ-2")
    obj, shown = _make_start_bot(db)

    asyncio.run(obj.cmd_start(_start_update(333, "jiez_ez"), None))

    assert db.get_athlete_by_telegram_id(333)["username"] == "jiez_ez"
    assert shown == [True]


def test_cmd_start_clears_username_removed_in_telegram(tmp_path):
    db = Database(db_path=str(tmp_path / "start2.db"))
    db.register_athlete(334, "gone_nick", "Без Ника", "U18", "Славянка ЧКПЗ-2")
    obj, shown = _make_start_bot(db)

    asyncio.run(obj.cmd_start(_start_update(334, None), None))

    assert db.get_athlete_by_telegram_id(334)["username"] is None
    assert shown == [True]


def test_callback_handler_syncs_username_from_telegram(tmp_path):
    from bot import SportHealthBot
    db = Database(db_path=str(tmp_path / "cb.db"))
    db.register_athlete(335, "old_nick", "Черепанова Виктория", "U18", "Славянка ЧКПЗ-2")
    obj = object.__new__(SportHealthBot)
    obj.db = db
    obj.rate_limiter = defaultdict(list)
    obj.user_states = {}

    async def fake_menu(update, ctx):
        pass

    obj.show_main_menu = fake_menu

    class _Q:
        data = "main_menu"

        def __init__(self):
            self.from_user = SimpleNamespace(id=335, username="jiez_ez", first_name=None)

        async def answer(self, *a, **k):
            pass

    update = SimpleNamespace(callback_query=_Q(),
                             effective_user=SimpleNamespace(id=335),
                             message=None)
    asyncio.run(obj.callback_handler(update, None))

    assert db.get_athlete_by_telegram_id(335)["username"] == "jiez_ez"
