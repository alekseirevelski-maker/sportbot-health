#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Синхронизировать athletes.username из Telegram (Bot API getChat).

Зачем: username в БД пишется только при регистрации и устаревает (у #77 в БД
NULL, а в Telegram @jiez_ez). Кнопка «💬 Написать» строит https://t.me/<username>,
поэтому без свежего username врач снова получает нерабочую tg://user?id=.

Правила docs/DEPLOY.md (6–7): запуск после вне-серверной копии БД, dry-run по
умолчанию, --apply — только по согласию владельца. Повторный запуск идемпотентен
(второй dry-run показывает 0 изменений). Ошибка getChat по одному спортсмену
не затирает его username и не мешает остальным.

Запуск на сервере (из /opt/telegram-bots/sport-health):
    python3 scripts/backfill_usernames.py                  # dry-run
    python3 scripts/backfill_usernames.py --apply          # записать
"""
import argparse
import json
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

DEFAULT_DB = "data/sport_health.db"


def fetch_username(token, chat_id, tries=3, timeout=20, pause=1.0):
    """Вернуть username из getChat (None, если его нет). Токен не светим в ошибках."""
    url = f"https://api.telegram.org/bot{token}/getChat"
    body = json.dumps({"chat_id": chat_id}).encode()
    last_exc = None
    for attempt in range(tries):
        req = urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                payload = json.loads(resp.read().decode())
            if not payload.get("ok"):
                raise RuntimeError(payload.get("description") or "getChat: not ok")
            return (payload.get("result") or {}).get("username") or None
        except Exception as e:  # noqa: BLE001 — наружу отдаём только тип
            last_exc = e
            if attempt + 1 < tries:
                time.sleep(pause * (attempt + 1))
    raise last_exc


def make_fetcher(token, tries=3):
    def _fetch(chat_id):
        return fetch_username(token, chat_id, tries=tries)
    return _fetch


def plan(db_path, fetch_fn, apply_changes=False, verbose=True):
    """Собрать (и опционально применить) синхронизацию username.

    fetch_fn(chat_id) -> str | None (None — username в Telegram отсутствует).
    Возвращает {"checked", "changes": [{id, old, new}], "errors": [(id, тип)],
    "unchanged"}.
    """
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT id, telegram_id, username FROM athletes ORDER BY id"
        ).fetchall()
        changes = []
        errors = []
        unchanged = 0
        checked = 0
        for r in rows:
            if not r["telegram_id"]:
                continue
            checked += 1
            try:
                fetched = fetch_fn(r["telegram_id"])
            except Exception as e:  # noqa: BLE001 — сбой по одному не валит остальных
                errors.append((r["id"], type(e).__name__))
                continue
            new = (fetched or "").strip().lstrip("@") or None
            old = r["username"]
            if new != old:
                changes.append({"id": r["id"], "old": old, "new": new})
            else:
                unchanged += 1

        if verbose:
            print("Проверено профилей в Telegram: %d (ошибок getChat: %d)"
                  % (checked, len(errors)))
            print("Изменений username: %d" % len(changes))
            for c in changes:
                print("  #%-4s %s → %s" % (c["id"], c["old"], c["new"]))
            for aid, kind in errors:
                print("  ! #%s ошибка %s — запись не тронута" % (aid, kind))
            if not apply_changes:
                print("DRY-RUN: база не изменена (нужен --apply)")

        if apply_changes and changes:
            con.executemany(
                "UPDATE athletes SET username = ? WHERE id = ?",
                [(c["new"], c["id"]) for c in changes],
            )
            con.commit()
            if verbose:
                print("Применено изменений: %d" % len(changes))
        return {"checked": checked, "changes": changes, "errors": errors,
                "unchanged": unchanged}
    finally:
        con.close()


def main(argv=None):
    ap = argparse.ArgumentParser(description="Бэкфилл athletes.username из Telegram getChat")
    ap.add_argument("db", nargs="?", default=DEFAULT_DB,
                    help="путь к БД (по умолчанию %s)" % DEFAULT_DB)
    ap.add_argument("--apply", action="store_true",
                    help="записать (по умолчанию dry-run)")
    args = ap.parse_args(argv)

    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    import config  # noqa: E402 — config сам читает .env
    if not config.BOT_TOKEN:
        raise SystemExit("BOT_TOKEN не задан (SPORT_BOT_TOKEN в .env)")

    res = plan(args.db, make_fetcher(config.BOT_TOKEN), apply_changes=args.apply)
    if args.apply:
        con = sqlite3.connect(args.db)
        try:
            integrity = con.execute("PRAGMA integrity_check").fetchone()[0]
        finally:
            con.close()
        print("integrity_check: %s" % integrity)
        if integrity != "ok":
            raise SystemExit("integrity_check не ok — проверить БД!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
