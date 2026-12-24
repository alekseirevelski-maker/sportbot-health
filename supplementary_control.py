# -*- coding: utf-8 -*-
"""«Допконтроль» — проверка достоверности самоотчётов и нагрузки спортсменов.

Модуль без Telegram/БД: принимает нормализованные строки опросов и часов
(словари из database.get_supplementary_wellness / get_supplementary_watch),
возвращает отчёты и готовый текст/кнопки для экранов бота.

Что проверяем (без доверия словам спортсмена):
  * физиологичность пульса покоя (ЧСС < 40 или > 110 — ошибка/опечатка);
  * резкий скачок ЧСС относительно личной медианы за 14 дней;
  * расхождение оценки сна и фактических часов (<6 ч при оценке «хорошо» и т.п.);
  * шаблонные ответы — одинаковые «сон/тонус/боль» 5+ дней подряд;
  * одинаковый пульс 5+ дней подряд (не измеряет, а копирует);
  * слишком быстрый проход опроса (новое поле survey_duration_sec);
  * нагрузка sRPE × минуты: рост недельного объёма > 50% и ACWR;
  * расхождения с данными часов (если спортсмен их выгрузил);
  * пропуски опросов (слепые зоны мониторинга);
  * логические нестыковки (тренировка без sRPE, sRPE без тренировки,
    лёгкая нагрузка при плохом самочувствии).
"""
import logging
import math
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

SEPARATOR = "━━━━━━━━━━━━━━━━━━━━━━━━━━"
WINDOW_DAYS = 14          # окно показа/сигналов
HISTORY_DAYS = 35         # сколько дней истории грузим из БД (база + 28 дн. нагрузки)
LOAD_WINDOW_DAYS = 28

# Пороги (калибруются на данных команды)
RHR_MIN = 40
RHR_MAX = 110
RHR_SPIKE_WARN = 10       # +10 к личной медиане → жёлтый
RHR_SPIKE_RED = 16        # +16 → красный
RHR_BASELINE_MIN_DAYS = 5
SLEEP_GOOD_SCORE = 5      # 1-7, 7 = отлично
SLEEP_BAD_SCORE = 3
SLEEP_LOW_HOURS = 6.0
SLEEP_HIGH_HOURS = 8.5
FLATLINE_WARN = 5
FLATLINE_RED = 14
RHR_REPEAT_DAYS = 5
MISSING_WARN = 3
MISSING_RED = 7
FAST_SURVEY_SEC_FULL = 20
FAST_SURVEY_SEC_SIMPLE = 10
SRPE_LOW = 3
READINESS_LOW = 4
FATIGUE_LOW = 3
LOAD_SPIKE_WARN = 1.5     # неделя к прошлой неделе +50%
LOAD_SPIKE_RED = 1.8
LOAD_MIN_WEEK_COV = 4     # минимум известных дней в неделе для расчёта
LOAD_MIN_CHRONIC_COV = 14  # минимум известных дней в 28-дневном окне для ACWR
WATCH_SLEEP_DIFF = 1.5    # ч
WATCH_RHR_DIFF = 10       # уд/мин
PAGE_SIZE = 8


# ==================== утилиты ====================

def _to_date(value) -> Optional[date]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except (ValueError, TypeError):
        return None


def _to_int(value) -> Optional[int]:
    if value is None or value == "":
        return None
    try:
        return int(round(float(value)))
    except (ValueError, TypeError):
        return None


def _to_float(value) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        return float(str(value).replace(",", "."))
    except (ValueError, TypeError):
        return None


def _fmt_day(d: date) -> str:
    return d.strftime("%d.%m")


def _fmt_range(start: date, end: date) -> str:
    if start == end:
        return _fmt_day(start)
    return f"{_fmt_day(start)}–{_fmt_day(end)}"


def _flag(severity: str, code: str, text: str, short: str,
          d: Optional[date] = None, **extra) -> Dict[str, Any]:
    item = {"severity": severity, "code": code, "text": text, "short": short,
            "date": d.isoformat() if d else None}
    item.update(extra)
    return item


def _norm_row(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    d = _to_date(row.get("survey_date"))
    if d is None:
        return None
    return {
        "date": d,
        "protocol": row.get("protocol_type") or "full",
        "sleep": _to_int(row.get("sleep_score")),
        "fatigue": _to_int(row.get("fatigue_score")),
        "soreness": _to_int(row.get("muscle_soreness")),
        "readiness": _to_int(row.get("readiness")),
        "rhr": _to_int(row.get("resting_hr")),
        "had_training": _to_int(row.get("had_training")),
        "srpe": _to_int(row.get("sRPE_score")),
        "sleep_hours": _to_float(row.get("sleep_hours")),
        "minutes": _to_int(row.get("training_minutes")),
        "duration_sec": _to_int(row.get("survey_duration_sec")),
    }


def _norm_watch(row: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    d = _to_date(row.get("record_date"))
    if d is None:
        return None
    return {
        "date": d,
        "rhr": _to_int(row.get("resting_hr")),
        "sleep_hours": _to_float(row.get("sleep_hours")),
        "steps": _to_int(row.get("steps")),
        "hrv": _to_float(row.get("hrv")),
    }


# ==================== анализ ====================

def _rhr_baseline_before(rows: List[Dict[str, Any]], idx: int) -> Optional[float]:
    """Личная медиана ЧСС по опросам за 14 дней до текущего (не включая его)."""
    cur = rows[idx]["date"]
    vals = []
    for j in range(idx - 1, -1, -1):
        prev = rows[j]
        if (cur - prev["date"]).days > WINDOW_DAYS:
            break
        if prev["rhr"] is not None:
            vals.append(prev["rhr"])
    if len(vals) < RHR_BASELINE_MIN_DAYS:
        return None
    return float(median(vals))


def _day_flags(row: Dict[str, Any], rhr_base: Optional[float]) -> List[Dict[str, Any]]:
    """Сигналы одного дня (без паттернов и оконных)."""
    flags: List[Dict[str, Any]] = []
    d = row["date"]
    day = _fmt_day(d)
    rhr = row["rhr"]

    if rhr is not None and (rhr < RHR_MIN or rhr > RHR_MAX):
        flags.append(_flag(
            "red", "rhr_outlier",
            f"{day} — ЧСС {rhr}: вне физиологического диапазона ({RHR_MIN}-{RHR_MAX}), проверь замер",
            f"ЧСС {rhr} — вне нормы", d))
    elif rhr is not None and rhr_base is not None:
        delta = rhr - rhr_base
        if delta >= RHR_SPIKE_WARN:
            severity = "red" if delta >= RHR_SPIKE_RED else "yellow"
            flags.append(_flag(
                severity, "rhr_spike",
                f"{day} — ЧСС {rhr}: +{int(round(delta))} к личной медиане "
                f"(~{int(round(rhr_base))}), проверь сон/болезнь/замер",
                f"ЧСС {rhr} (+{int(round(delta))} к норме)", d))

    ss, sh = row["sleep"], row["sleep_hours"]
    if ss is not None and sh is not None:
        if ss >= SLEEP_GOOD_SCORE and sh < SLEEP_LOW_HOURS:
            flags.append(_flag(
                "yellow", "sleep_mismatch",
                f"{day} — сон оценён {ss}/7, а фактически {sh:g} ч (<{SLEEP_LOW_HOURS:g} ч)",
                f"сон {ss}/7 при {sh:g} ч", d))
        elif ss <= SLEEP_BAD_SCORE and sh >= SLEEP_HIGH_HOURS:
            flags.append(_flag(
                "yellow", "sleep_mismatch",
                f"{day} — сон оценён {ss}/7, а фактически {sh:g} ч "
                f"(оценка и часы расходятся)",
                f"сон {ss}/7 при {sh:g} ч", d))

    duration = row["duration_sec"]
    if duration is not None:
        limit = FAST_SURVEY_SEC_SIMPLE if row["protocol"] == "simple" else FAST_SURVEY_SEC_FULL
        if duration < limit:
            flags.append(_flag(
                "yellow", "fast_survey",
                f"{day} — опрос пройден за {duration} с (быстрее {limit} с), "
                f"похоже на ответы «на автомате»",
                f"опрос за {duration} с", d))

    srpe, had = row["srpe"], row["had_training"]
    if had == 1 and srpe is None:
        flags.append(_flag(
            "yellow", "training_without_srpe",
            f"{day} — отмечена тренировка, но не указана нагрузка (sRPE)",
            "тренировка без sRPE", d))
    if had == 0 and srpe is not None:
        flags.append(_flag(
            "yellow", "srpe_without_training",
            f"{day} — указана нагрузка sRPE {srpe}, но тренировки не было",
            "sRPE без тренировки", d))
    if srpe is not None and srpe <= SRPE_LOW:
        readiness, fatigue = row["readiness"], row["fatigue"]
        bad_state = ((readiness is not None and readiness <= READINESS_LOW)
                     or (fatigue is not None and fatigue <= FATIGUE_LOW))
        if bad_state:
            parts = []
            if readiness is not None:
                parts.append(f"готовность {readiness}/10")
            if fatigue is not None:
                parts.append(f"тонус {fatigue}/7")
            flags.append(_flag(
                "yellow", "srpe_low_bad_state",
                f"{day} — нагрузка {srpe}/10 при плохом самочувствии "
                f"({', '.join(parts)}): возможно, нагрузка занижена",
                f"нагрузка {srpe}/10 при плохом состоянии", d))
    return flags


def _flatline_patterns(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Одинаковые ответы (сон/тонус/боль) и одинаковый пульс N дней подряд."""
    flags: List[Dict[str, Any]] = []

    def _runs(values, key_fn, min_len, code, severity_fn, text_fn, short_fn):
        run_start = 0
        for i in range(1, len(rows) + 1):
            same = False
            if i < len(rows):
                gap = (rows[i]["date"] - rows[i - 1]["date"]).days
                cur_v, prev_v = key_fn(rows[i]), key_fn(rows[i - 1])
                same = gap <= 1 and cur_v is not None and cur_v == prev_v
            if not same:
                length = i - run_start
                if length >= min_len:
                    s, e = rows[run_start]["date"], rows[i - 1]["date"]
                    value = key_fn(rows[i - 1])
                    flags.append(_flag(
                        severity_fn(length), code,
                        text_fn(s, e, length, value),
                        short_fn(length, value), e))
                run_start = i

    _runs(
        rows,
        lambda r: (r["sleep"], r["fatigue"], r["soreness"])
        if None not in (r["sleep"], r["fatigue"], r["soreness"]) else None,
        FLATLINE_WARN, "flatline",
        lambda n: "red" if n >= FLATLINE_RED else "yellow",
        lambda s, e, n, v: f"{_fmt_range(s, e)} — {n} дн. подряд одинаковые ответы "
                           f"(сон/тонус/боль {v[0]}/{v[1]}/{v[2]})",
        lambda n, v: f"{n} дн. одинаковые ответы",
    )
    _runs(
        rows,
        lambda r: r["rhr"],
        RHR_REPEAT_DAYS, "rhr_flat",
        lambda n: "yellow",
        lambda s, e, n, v: f"{_fmt_range(s, e)} — {n} дн. подряд одинаковый пульс {v} "
                           f"(возможно, не измеряет)",
        lambda n, v: f"пульс {v} {n} дн. подряд",
    )
    return flags


def _load_metrics(rows_by_date: Dict[date, Dict[str, Any]], today: date) -> Dict[str, Any]:
    """sRPE × минуты: недельный объём, прошлая неделя, ACWR (7 дн. / 28 дн.)."""
    def day_load(d: date) -> Optional[float]:
        r = rows_by_date.get(d)
        if not r:
            return None  # нет опроса — не знаем
        if r["had_training"] == 0:
            return 0.0
        if r["had_training"] == 1 and r["srpe"] is not None and r["minutes"] is not None:
            return float(r["srpe"] * r["minutes"])
        return None

    days = [day_load(today - timedelta(days=i)) for i in range(LOAD_WINDOW_DAYS)]
    week = days[:7]
    prev = days[7:14]
    chronic_known = [x for x in days if x is not None]
    week_cov = sum(1 for x in week if x is not None)
    prev_cov = sum(1 for x in prev if x is not None)
    week_train_days = sum(1 for x in week if x is not None and x > 0)
    prev_train_days = sum(1 for x in prev if x is not None and x > 0)

    # Неделя без известной длительности тренировок (старые данные, где минуты
    # ещё не спрашивали) — это не «0 AU», а «данных мало».
    week_load = (float(sum(x for x in week if x is not None))
                 if week_cov >= LOAD_MIN_WEEK_COV and week_train_days >= 1 else None)
    prev_load = (float(sum(x for x in prev if x is not None))
                 if prev_cov >= LOAD_MIN_WEEK_COV and prev_train_days >= 1 else None)

    acwr = None
    if (week_cov >= LOAD_MIN_WEEK_COV and week_train_days >= 1
            and len(chronic_known) >= LOAD_MIN_CHRONIC_COV):
        mean_week = sum(x for x in week if x is not None) / week_cov
        mean_28 = sum(chronic_known) / len(chronic_known)
        if mean_28 > 0:
            acwr = round(mean_week / mean_28, 2)

    return {
        "week_load": round(week_load, 0) if week_load is not None else None,
        "prev_week_load": round(prev_load, 0) if prev_load is not None else None,
        "acwr": acwr,
        "week_train_days": week_train_days,
        "load_known_days_28": len(chronic_known),
    }


def _load_flags(load: Dict[str, Any]) -> List[Dict[str, Any]]:
    flags = []
    week, prev = load.get("week_load"), load.get("prev_week_load")
    if week is None or prev is None:
        return flags
    if prev > 0 and load.get("week_train_days", 0) >= 2:
        ratio = week / prev
        if ratio >= LOAD_SPIKE_WARN:
            severity = "red" if ratio >= LOAD_SPIKE_RED else "yellow"
            pct = int(round((ratio - 1) * 100))
            flags.append(_flag(
                severity, "load_spike",
                f"нагрузка за 7 дн. {week:.0f} AU — на {pct}% выше прошлой недели "
                f"({prev:.0f} AU)",
                f"нагрузка +{pct}% за неделю"))
    return flags


def _watch_flags(rows: List[Dict[str, Any]], watch: List[Dict[str, Any]],
                 today: date, window_start: date) -> List[Dict[str, Any]]:
    flags: List[Dict[str, Any]] = []
    by_date = {r["date"]: r for r in rows}
    w_by_date = {w["date"]: w for w in watch}
    uncovered = []
    for wd, w in sorted(w_by_date.items()):
        if wd < window_start or wd > today:
            continue
        r = by_date.get(wd)
        day = _fmt_day(wd)
        if not r:
            uncovered.append(wd)
            continue
        if w["sleep_hours"] is not None and r["sleep_hours"] is not None:
            diff = abs(w["sleep_hours"] - r["sleep_hours"])
            if diff >= WATCH_SLEEP_DIFF:
                flags.append(_flag(
                    "yellow", "watch_sleep_mismatch",
                    f"{day} — сон: в опросе {r['sleep_hours']:g} ч, по часам "
                    f"{w['sleep_hours']:g} ч (расхождение {diff:.1f} ч)",
                    f"сон опрос/часы {r['sleep_hours']:g}/{w['sleep_hours']:g} ч", wd))
        if w["rhr"] is not None and r["rhr"] is not None:
            diff = abs(w["rhr"] - r["rhr"])
            if diff >= WATCH_RHR_DIFF:
                flags.append(_flag(
                    "yellow", "watch_rhr_mismatch",
                    f"{day} — пульс: в опросе {r['rhr']}, по часам {w['rhr']} "
                    f"(расхождение {diff})",
                    f"ЧСС опрос/часы {r['rhr']}/{w['rhr']}", wd))
    if len(uncovered) >= 2:
        flags.append(_flag(
            "yellow", "watch_without_survey",
            f"есть данные часов за {len(uncovered)} дн. без опроса "
            f"(последний {_fmt_day(uncovered[-1])})",
            f"часы без опроса {len(uncovered)} дн.", uncovered[-1]))
    return flags


def analyze_athlete(athlete: Dict[str, Any], wellness_rows: Iterable[Dict[str, Any]],
                    today: date, watch_rows: Optional[Iterable[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Собрать отчёт «Допконтроля» по одному спортсмену."""
    raw_rows = sorted(
        (r for r in (_norm_row(x) for x in wellness_rows) if r is not None),
        key=lambda r: r["date"])
    raw_watch = sorted(
        (w for w in (_norm_watch(x) for x in (watch_rows or [])) if w is not None),
        key=lambda w: w["date"])
    window_start = today - timedelta(days=WINDOW_DAYS - 1)

    flags: List[Dict[str, Any]] = []
    day_flags_map: Dict[date, List[Dict[str, Any]]] = {}
    window_rows: List[Dict[str, Any]] = []

    for idx, row in enumerate(raw_rows):
        if row["date"] < window_start or row["date"] > today:
            continue
        window_rows.append(row)
        base = _rhr_baseline_before(raw_rows, idx)
        dflags = _day_flags(row, base)
        day_flags_map[row["date"]] = dflags
        flags.extend(dflags)

    flags.extend(_flatline_patterns(window_rows))
    flags.extend(_watch_flags(raw_rows, raw_watch, today, window_start))

    # Пропуск опросов: 3-6 дн. — жёлтый, 7-13 дн. — красный. От 14 дней —
    # спортсмен выпал из мониторинга целиком: статус ⚪ «нет данных», не красный
    # (иначе в старых командах красный список тонет в давно неактивных).
    if raw_rows:
        last_date = raw_rows[-1]["date"]
        gap = (today - last_date).days if last_date <= today else 0
        if MISSING_WARN <= gap < WINDOW_DAYS:
            severity = "red" if gap >= MISSING_RED else "yellow"
            flags.append(_flag(
                severity, "missing_survey",
                f"нет опросов {gap} дн. (последний {_fmt_day(last_date)})",
                f"нет опросов {gap} дн.", last_date))

    rows_by_date = {r["date"]: r for r in raw_rows if window_start <= r["date"] <= today}
    load = _load_metrics({r["date"]: r for r in raw_rows}, today)
    flags.extend(_load_flags(load))

    # Сортировка: красные выше, затем свежие
    flags.sort(key=lambda f: (0 if f["severity"] == "red" else 1,
                              -date.fromisoformat(f["date"]).toordinal() if f["date"] else 0))

    # Дни для детального экрана (последние 7 в окне, новые сверху)
    days = []
    for r in sorted(window_rows, key=lambda r: r["date"], reverse=True)[:7]:
        dflags = day_flags_map.get(r["date"], [])
        worst = "red" if any(f["severity"] == "red" for f in dflags) else (
            "yellow" if dflags else None)
        item = dict(r)
        item["worst"] = worst
        item["load"] = (r["srpe"] * r["minutes"]
                        if r["srpe"] is not None and r["minutes"] is not None else None)
        days.append(item)

    rhr_vals_28 = [r["rhr"] for r in raw_rows
                   if r["rhr"] is not None and (today - r["date"]).days < LOAD_WINDOW_DAYS
                   and r["date"] <= today]
    rhr_median = float(median(rhr_vals_28)) if rhr_vals_28 else None
    sleep_hours_14 = [r["sleep_hours"] for r in window_rows if r["sleep_hours"] is not None]
    sleep_scores_14 = [r["sleep"] for r in window_rows if r["sleep"] is not None]
    latest_rhr = next((r["rhr"] for r in reversed(window_rows) if r["rhr"] is not None), None)
    watch_days_14 = sum(1 for w in raw_watch if window_start <= w["date"] <= today)

    stats = {
        "n_surveys_14": len(window_rows),
        "n_rows_all": len(raw_rows),
        "avg_sleep_hours_14": round(sum(sleep_hours_14) / len(sleep_hours_14), 1)
        if sleep_hours_14 else None,
        "avg_sleep_score_14": round(sum(sleep_scores_14) / len(sleep_scores_14), 1)
        if sleep_scores_14 else None,
        "rhr_median_28": rhr_median,
        "rhr_latest": latest_rhr,
        "watch_days_14": watch_days_14,
        "last_survey_date": raw_rows[-1]["date"].isoformat() if raw_rows else None,
        **load,
    }

    if not raw_rows and not raw_watch:
        status = "gray"
    elif any(f["severity"] == "red" for f in flags):
        status = "red"
    elif flags:
        status = "yellow"
    elif not window_rows and not any(w["date"] >= window_start for w in raw_watch):
        status = "gray"
    else:
        status = "green"

    return {
        "athlete_id": athlete.get("id"),
        "name": athlete.get("full_name") or f"#{athlete.get('id')}",
        "team": athlete.get("team") or "?",
        "age_group": athlete.get("age_group") or "",
        "status": status,
        "flags": flags,
        "days": days,
        "stats": stats,
    }


def build_reports(athletes: Iterable[Dict[str, Any]], wellness_rows: Iterable[Dict[str, Any]],
                  watch_rows: Optional[Iterable[Dict[str, Any]]], today: date) -> List[Dict[str, Any]]:
    """Отчёты по всем спортсменам; сортировка: 🔴 → 🟡 → 🟢 → ⚪."""
    by_athlete: Dict[int, List[Dict[str, Any]]] = {}
    for r in wellness_rows:
        by_athlete.setdefault(r.get("athlete_id"), []).append(r)
    watch_by_athlete: Dict[int, List[Dict[str, Any]]] = {}
    for w in (watch_rows or []):
        watch_by_athlete.setdefault(w.get("athlete_id"), []).append(w)

    reports = []
    for a in athletes:
        aid = a.get("id")
        reports.append(analyze_athlete(
            a, by_athlete.get(aid, []), today, watch_by_athlete.get(aid, [])))

    order = {"red": 0, "yellow": 1, "green": 2, "gray": 3}
    reports.sort(key=lambda r: (order.get(r["status"], 9),
                                -len(r["flags"]),
                                str(r.get("name") or "").lower()))
    return reports


# ==================== отрисовка ====================

def _clip_names(names: List[str], limit: int = 320) -> str:
    out = ""
    for i, n in enumerate(names):
        part = n if i == 0 else ", " + n
        if len(out) + len(part) > limit:
            return out + f" … (+{len(names) - i})"
        out += part
    return out


def _btn_name(name: str, limit: int = 26) -> str:
    return name if len(name) <= limit else name[:limit - 1] + "…"


def render_overview(reports: List[Dict[str, Any]], today: date,
                    page: int = 0, page_size: int = PAGE_SIZE) -> Tuple[str, List[List[Tuple[str, str]]]]:
    """Экран списка: 🔴/🟡 с причинами, 🟢/⚪ сводно. Постранично для флаговых."""
    flagged = [r for r in reports if r["status"] in ("red", "yellow")]
    green = [r for r in reports if r["status"] == "green"]
    gray = [r for r in reports if r["status"] == "gray"]
    red_n = sum(1 for r in flagged if r["status"] == "red")
    yellow_n = len(flagged) - red_n

    pages = max(1, math.ceil(len(flagged) / page_size)) if flagged else 1
    page = min(max(0, int(page or 0)), pages - 1)
    chunk = flagged[page * page_size:(page + 1) * page_size]

    text = (f"🧪 *Допконтроль* — проверка данных\n"
            f"за {WINDOW_DAYS} дней · {today.strftime('%d.%m.%Y')} · "
            f"спортсменов: {len(reports)}\n{SEPARATOR}\n\n")

    if not reports:
        text += "В ваших командах нет активных спортсменов.\n"
    elif not flagged:
        text += "🟢 Подозрительных данных не найдено.\n\n"
    else:
        text += (f"🔴 требуют разбора: {red_n} · 🟡 есть замечания: {yellow_n} · "
                 f"🟢 чисто: {len(green)}")
        if gray:
            text += f" · ⚪ нет данных: {len(gray)}"
        text += "\n\n"
        for r in chunk:
            icon = "🔴" if r["status"] == "red" else "🟡"
            reasons = []
            seen_codes = set()
            for f in r["flags"]:
                if f["code"] in seen_codes:
                    continue
                seen_codes.add(f["code"])
                reasons.append(f["short"])
                if len(reasons) == 2:
                    break
            unique_total = len({f["code"] for f in r["flags"]})
            more = unique_total - len(reasons)
            line = f"{icon} *{r['name']}* ({r['team']}): " + "; ".join(reasons)
            if more > 0:
                line += f" (+{more})"
            text += line + "\n"
        if pages > 1:
            text += f"\nСтраница {page + 1}/{pages}\n"

    if green:
        text += f"\n🟢 *Без замечаний ({len(green)}):* {_clip_names([r['name'] for r in green])}\n"
    if gray:
        gray_names = []
        for r in gray:
            last = r["stats"].get("last_survey_date")
            if last:
                days = max(0, (today - date.fromisoformat(last)).days)
                gray_names.append(f"{r['name']} ({days} дн.)")
            else:
                gray_names.append(r["name"])
        text += (f"\n⚪ *Нет опросов за {WINDOW_DAYS} дней ({len(gray)}):* "
                 f"{_clip_names(gray_names)}\n")

    buttons: List[List[Tuple[str, str]]] = []
    for r in chunk:
        buttons.append([(f"🧪 {_btn_name(r['name'])}", f"sup_athlete_{r['athlete_id']}")])
    if pages > 1:
        nav = []
        if page > 0:
            nav.append(("⬅️ Назад", f"sup_page_{page - 1}"))
        if page < pages - 1:
            nav.append(("➡️ Ещё", f"sup_page_{page + 1}"))
        if nav:
            buttons.append(nav)
    buttons.append([("🔄 Обновить", f"sup_page_{page}"), ("🏠 Главное меню", "main_menu")])
    return text, buttons


def render_athlete(report: Dict[str, Any], today: date) -> Tuple[str, List[List[Tuple[str, str]]]]:
    """Детальный экран спортсмена: сводка, сигналы, последние 7 дней."""
    st = report.get("stats", {})
    name = report.get("name") or f"#{report.get('athlete_id')}"
    age = report.get("age_group") or ""
    text = (f"🧪 *Допконтроль: {name}*\n"
            f"🏀 {report.get('team') or '?'}" + (f" · {age}" if age else "") + "\n"
            f"{SEPARATOR}\n\n")

    if report["status"] == "gray":
        text += f"⚪ За последние {WINDOW_DAYS} дней опросов не было — оценивать нечего.\n"
    else:
        text += (f"📊 За {WINDOW_DAYS} дн.: опросов *{st.get('n_surveys_14', 0)}/{WINDOW_DAYS}*")
        if st.get("avg_sleep_hours_14") is not None:
            text += f" · сон {st['avg_sleep_hours_14']:g} ч"
        if st.get("rhr_median_28") is not None:
            text += f" · ЧСС медиана {st['rhr_median_28']:g}"
            if st.get("rhr_latest") is not None:
                text += f" (последний {st['rhr_latest']})"
        text += "\n"

        week = st.get("week_load")
        prev = st.get("prev_week_load")
        if week is not None:
            load_line = f"🏋️ Нагрузка: 7 дн. {week:.0f} AU"
            if prev is not None:
                load_line += f" · прошлая неделя {prev:.0f} AU"
                if prev > 0:
                    pct = int(round((week / prev - 1) * 100))
                    load_line += f" ({pct:+d}%)"
            if st.get("acwr") is not None:
                load_line += f" · ACWR {st['acwr']:.2f}"
            text += load_line + "\n"
        else:
            text += "🏋️ Нагрузка: данных мало (нужны минуты тренировок в опросе)\n"
        if st.get("watch_days_14"):
            text += f"⌚ Данные часов: {st['watch_days_14']} дн. за {WINDOW_DAYS} дней\n"

        flags = report.get("flags") or []
        if flags:
            text += f"\n⚠️ *Сигналы ({len(flags)}):*\n"
            for f in flags:
                icon = "🔴" if f["severity"] == "red" else "🟡"
                text += f"{icon} {f['text']}\n"
        else:
            text += "\n🟢 Сигналов не найдено — самоотчёт выглядит согласованно.\n"

        days = report.get("days") or []
        if days:
            text += "\n📅 *Последние дни:*\n"
            for d in days:
                day_d = _to_date(d.get("date"))
                line = f"• {_fmt_day(day_d)} — сон {d['sleep']}/7"
                if d.get("sleep_hours") is not None:
                    line += f" ({d['sleep_hours']:g} ч)"
                if d.get("readiness") is not None:
                    line += f", готовность {d['readiness']}/10"
                if d.get("rhr") is not None:
                    line += f", ЧСС {d['rhr']}"
                if d.get("had_training"):
                    if d.get("srpe") is not None:
                        line += f", sRPE {d['srpe']}"
                        if d.get("minutes") is not None:
                            line += f"×{d['minutes']}={d['load']} AU"
                else:
                    line += ", без тренировки"
                icon = {"red": " 🔴", "yellow": " 🟡", None: " ✅"}[d.get("worst")]
                text += line + icon + "\n"

    aid = report.get("athlete_id")
    buttons = [
        [("🔄 Обновить", f"sup_athlete_{aid}")],
        [("🔙 К списку", "sup_report")],
        [("🏠 Главное меню", "main_menu")],
    ]
    return text, buttons
