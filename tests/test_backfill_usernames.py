# -*- coding: utf-8 -*-
"""Бэкфилл athletes.username из Telegram (scripts/backfill_usernames.py).

Dry-run по умолчанию ничего не пишет; --apply синхронизирует username
(включая очистку, если в Telegram username удалён). Ошибка getChat по
одному спортсмену не мешает остальным и не затирает его username."""
import sys
from pathlib import Path

SCRIPTS = str(Path(__file__).resolve().parent.parent / "scripts")
if SCRIPTS not in sys.path:
    sys.path.insert(0, SCRIPTS)

from backfill_usernames import plan  # noqa: E402
from database import Database  # noqa: E402


def _seed(tmp_path):
    path = tmp_path / "backfill.db"
    db = Database(db_path=str(path))
    db.register_athlete(111, "stale_name", "Первая", "U18", "Славянка ЧКПЗ-2")
    db.register_athlete(222, None, "Вторая", "U17", "Славянка ЧКПЗ-2")
    db.register_athlete(333, "same_name", "Третья", "U18", "Славянка ЧКПЗ-2")
    db.register_athlete(444, "gone_name", "Четвёртая", "U17", "Славянка ЧКПЗ-2")
    db.conn.close()
    return path


FETCH = {
    111: "fresh_name",
    222: "jiez_ez",
    333: "same_name",
    444: None,
}


def _fetch(chat_id):
    if chat_id not in FETCH:
        raise RuntimeError("chat not found")
    return FETCH[chat_id]


def _usernames(path):
    db = Database(db_path=str(path))
    try:
        return {a["telegram_id"]: a["username"] for a in db.get_all_athletes()}
    finally:
        db.conn.close()


def test_backfill_dry_run_reports_changes_without_writing(tmp_path):
    path = _seed(tmp_path)

    res = plan(str(path), _fetch, apply_changes=False, verbose=False)

    got = {(c["id"], c["old"], c["new"]) for c in res["changes"]}
    assert got == {
        (1, "stale_name", "fresh_name"),
        (2, None, "jiez_ez"),
        (4, "gone_name", None),
    }
    assert res["unchanged"] == 1
    assert res["errors"] == []
    # dry-run: БД не тронута
    assert _usernames(path) == {
        111: "stale_name", 222: None, 333: "same_name", 444: "gone_name",
    }


def test_backfill_apply_writes_usernames(tmp_path):
    path = _seed(tmp_path)

    plan(str(path), _fetch, apply_changes=True, verbose=False)

    assert _usernames(path) == {
        111: "fresh_name", 222: "jiez_ez", 333: "same_name", 444: None,
    }


def test_backfill_fetch_error_skips_athlete_and_continues(tmp_path):
    path = _seed(tmp_path)

    def flaky(chat_id):
        if chat_id == 111:
            raise RuntimeError("network down")
        return _fetch(chat_id)

    res = plan(str(path), flaky, apply_changes=True, verbose=False)

    assert [(cid, kind) for cid, kind in res["errors"]] == [(1, "RuntimeError")]
    assert _usernames(path)[111] == "stale_name"  # ошибку не затираем
    assert _usernames(path)[222] == "jiez_ez"     # остальные обновлены
    assert _usernames(path)[444] is None
