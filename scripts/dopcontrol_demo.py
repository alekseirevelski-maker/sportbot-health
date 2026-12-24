#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI-демо «Допконтроль» по копии БД (read-only, без Telegram).

Пример:
    python scripts/dopcontrol_demo.py --db /path/to/sport_health_copy.db
    python scripts/dopcontrol_demo.py --db backup.db --today 2026-12-16 --all-teams
"""
import argparse
import sqlite3
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import supplementary_control as sc  # noqa: E402
from database import ACTIVE_TEAMS  # noqa: E402

W_FIELDS = [
    "athlete_id", "survey_date", "protocol_type", "sleep_score", "fatigue_score",
    "muscle_soreness", "readiness", "resting_hr", "had_training", "sRPE_score",
    "sleep_hours", "training_minutes", "survey_duration_sec", "pain_nrs",
    "illness_flag", "analgesics",
]


def _cols(con, table):
    return {r[1] for r in con.execute(f"PRAGMA table_info({table})")}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", required=True, help="путь к копии БД (sqlite)")
    ap.add_argument("--today", default=None, help="дата отчёта YYYY-MM-DD (по умолчанию сегодня)")
    ap.add_argument("--all-teams", action="store_true", help="показать все команды, не только активные")
    ap.add_argument("--details", type=int, default=5, help="сколько карточек спортсменов напечатать")
    args = ap.parse_args()

    today = date.fromisoformat(args.today) if args.today else date.today()
    con = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    wcols = _cols(con, "daily_wellness")
    select = [f if f in wcols else f"NULL AS {f}" for f in W_FIELDS]
    wellness = [dict(r) for r in con.execute(
        f"SELECT {', '.join(select)} FROM daily_wellness ORDER BY survey_date")]
    athletes = [dict(r) for r in con.execute(
        "SELECT id, full_name, team, age_group FROM athletes ORDER BY id")]
    if not args.all_teams:
        athletes = [a for a in athletes if a.get("team") in set(ACTIVE_TEAMS)]

    watch = []
    if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='watch_data'").fetchone():
        wcols = _cols(con, "watch_data")
        wf = ["athlete_id", "record_date", "resting_hr", "sleep_hours", "steps", "hrv"]
        wsel = [f if f in wcols else f"NULL AS {f}" for f in wf]
        watch = [dict(r) for r in con.execute(f"SELECT {', '.join(wsel)} FROM watch_data")]

    reports = sc.build_reports(athletes, wellness, watch, today)
    text, _buttons = sc.render_overview(reports, today)
    print(text)

    flagged = [r for r in reports if r["status"] in ("red", "yellow")]
    print(f"\nВсего с сигналами: {len(flagged)} (карточек ниже: {min(args.details, len(flagged))})")
    for r in flagged[:args.details]:
        detail, _b = sc.render_athlete(r, today)
        print("\n" + "=" * 60 + "\n")
        print(detail)


if __name__ == "__main__":
    main()
