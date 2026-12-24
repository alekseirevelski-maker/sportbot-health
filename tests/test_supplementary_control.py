# -*- coding: utf-8 -*-
"""«🧪 Допконтроль»: проверка достоверности самоотчётов и нагрузки.

Чистые тесты правил (supplementary_control) + БД (миграция/сохранение/выборка)
+ обработчики бота (scope тренера, длительность тренировки в опросе).
"""
import asyncio
import time
from collections import defaultdict
from datetime import date, timedelta
from types import SimpleNamespace

from telegram.error import BadRequest

import supplementary_control as sc
from database import Database
from handlers_survey import SurveyMixin

TEAM_A = "ЧБК-Челябинская область"
TEAM_B = "Славянка ЧКПЗ-2"
DOCTOR_ID = 999101
COACH_A_ID = 999102
TODAY = date(2026, 12, 16)


def _athlete(aid=1, name="Тест Тестов", team=TEAM_A, age="U17"):
    return {"id": aid, "full_name": name, "team": team, "age_group": age}


def _row(days_ago=0, aid=1, **kw):
    base = {
        "athlete_id": aid,
        "survey_date": (TODAY - timedelta(days=days_ago)).isoformat(),
        "protocol_type": "full",
        "sleep_score": 6,
        "fatigue_score": 6,
        "muscle_soreness": 6,
        "readiness": 8,
        "resting_hr": 60,
        "had_training": 0,
        "sRPE_score": None,
        "sleep_hours": 7.5,
        "training_minutes": None,
        "survey_duration_sec": 60,
    }
    base.update(kw)
    return base


def _codes(report):
    return [f["code"] for f in report["flags"]]


def _clean_rows(aid=1, n=5):
    """Разные ответы без единого сигнала (сон/ЧСС/шкалы варьируются)."""
    triples = [(5, 5, 5), (6, 6, 5), (6, 5, 6), (7, 6, 6), (6, 6, 6)]
    rhrs = [60, 61, 59, 60, 62]
    hours = [7.0, 7.5, 8.0, 8.0, 7.5]
    out = []
    for i in range(n):
        s, f, m = triples[i % len(triples)]
        out.append(_row(days_ago=n - 1 - i, aid=aid, sleep_score=s, fatigue_score=f,
                        muscle_soreness=m, resting_hr=rhrs[i % len(rhrs)],
                        sleep_hours=hours[i % len(hours)]))
    return out


# ==================== чистые правила ====================

def test_gray_when_no_data():
    r = sc.analyze_athlete(_athlete(), [], TODAY)
    assert r["status"] == "gray"
    assert r["flags"] == []


def test_clean_varied_data_is_green():
    r = sc.analyze_athlete(_athlete(), _clean_rows(), TODAY)
    assert r["flags"] == [], _codes(r)
    assert r["status"] == "green"
    assert r["stats"]["n_surveys_14"] == 5


def test_rhr_outliers_are_red():
    for bad in (220, 30, 39, 111):
        r = sc.analyze_athlete(_athlete(), [_row(resting_hr=bad)], TODAY)
        assert "rhr_outlier" in _codes(r), bad
        assert r["status"] == "red"
        f = next(x for x in r["flags"] if x["code"] == "rhr_outlier")
        assert f["severity"] == "red"
        assert str(bad) in f["text"]


def test_rhr_spike_yellow_and_red():
    prior = []
    rhrs = [60, 61, 59, 60, 62, 58]
    triples = [(5, 5, 5), (6, 6, 5), (6, 5, 6), (7, 6, 6), (6, 6, 6), (5, 6, 5)]
    for i, hr in enumerate(rhrs):
        s, f, m = triples[i]
        prior.append(_row(days_ago=6 - i, resting_hr=hr, sleep_score=s,
                          fatigue_score=f, muscle_soreness=m))
    yellow = sc.analyze_athlete(_athlete(), prior + [_row(days_ago=0, resting_hr=72)], TODAY)
    f_y = next(x for x in yellow["flags"] if x["code"] == "rhr_spike")
    assert f_y["severity"] == "yellow"
    assert "+12" in f_y["short"]

    red = sc.analyze_athlete(_athlete(), prior + [_row(days_ago=0, resting_hr=78)], TODAY)
    f_r = next(x for x in red["flags"] if x["code"] == "rhr_spike")
    assert f_r["severity"] == "red"


def test_sleep_mismatch_both_directions():
    good = sc.analyze_athlete(
        _athlete(), [_row(sleep_score=6, sleep_hours=5.0)], TODAY)
    assert "sleep_mismatch" in _codes(good)
    bad = sc.analyze_athlete(
        _athlete(), [_row(sleep_score=3, sleep_hours=9.0)], TODAY)
    assert "sleep_mismatch" in _codes(bad)


def test_flatline_5_days_yellow_and_14_red():
    rhrs = [58, 60, 62, 64, 58, 60, 62, 64, 58, 60, 62, 64, 58, 60]
    rows5 = [_row(days_ago=4 - i, resting_hr=rhrs[i],
                  sleep_score=6, fatigue_score=6, muscle_soreness=6)
             for i in range(5)]
    rep5 = sc.analyze_athlete(_athlete(), rows5, TODAY)
    fl5 = next(f for f in rep5["flags"] if f["code"] == "flatline")
    assert fl5["severity"] == "yellow"
    assert "5 дн." in fl5["text"]

    rows14 = [_row(days_ago=13 - i, resting_hr=rhrs[i],
                   sleep_score=6, fatigue_score=6, muscle_soreness=6)
              for i in range(14)]
    rep14 = sc.analyze_athlete(_athlete(), rows14, TODAY)
    fl14 = next(f for f in rep14["flags"] if f["code"] == "flatline")
    assert fl14["severity"] == "red"
    assert "14 дн." in fl14["text"]

    # разрыв в 2 дня рвёт серию: 4 дня + 1 день — не сигнал
    rows_gap = [_row(days_ago=d, sleep_score=6, fatigue_score=6, muscle_soreness=6,
                     resting_hr=rhrs[i])
                for i, d in enumerate([5, 4, 3, 2, 0])]
    rep_gap = sc.analyze_athlete(_athlete(), rows_gap, TODAY)
    assert "flatline" not in _codes(rep_gap)


def test_rhr_flat_5_days():
    triples = [(5, 5, 5), (6, 6, 5), (6, 5, 6), (7, 6, 6), (5, 6, 5)]
    hours = [7.0, 7.5, 8.0, 7.5, 7.0]
    rows = []
    for i in range(5):
        s, f, m = triples[i]
        rows.append(_row(days_ago=4 - i, resting_hr=58, sleep_score=s,
                         fatigue_score=f, muscle_soreness=m, sleep_hours=hours[i]))
    r = sc.analyze_athlete(_athlete(), rows, TODAY)
    assert "rhr_flat" in _codes(r)


def test_fast_survey_thresholds():
    full = sc.analyze_athlete(
        _athlete(), [_row(protocol_type="full", survey_duration_sec=12)], TODAY)
    assert "fast_survey" in _codes(full)
    simple_ok = sc.analyze_athlete(
        _athlete(), [_row(protocol_type="simple", survey_duration_sec=12)], TODAY)
    assert "fast_survey" not in _codes(simple_ok)
    simple_fast = sc.analyze_athlete(
        _athlete(), [_row(protocol_type="simple", survey_duration_sec=8)], TODAY)
    assert "fast_survey" in _codes(simple_fast)


def test_srpe_inconsistencies():
    r1 = sc.analyze_athlete(_athlete(), [_row(had_training=1, sRPE_score=None)], TODAY)
    assert "training_without_srpe" in _codes(r1)
    r2 = sc.analyze_athlete(_athlete(), [_row(had_training=0, sRPE_score=5)], TODAY)
    assert "srpe_without_training" in _codes(r2)
    r3 = sc.analyze_athlete(
        _athlete(), [_row(had_training=1, sRPE_score=2, training_minutes=60,
                          readiness=3, fatigue_score=3)], TODAY)
    assert "srpe_low_bad_state" in _codes(r3)


def test_missing_survey_3_7_and_gray_14():
    y = sc.analyze_athlete(_athlete(), [_row(days_ago=4)], TODAY)
    assert next(f for f in y["flags"] if f["code"] == "missing_survey")["severity"] == "yellow"
    r = sc.analyze_athlete(_athlete(), [_row(days_ago=8)], TODAY)
    assert next(f for f in r["flags"] if f["code"] == "missing_survey")["severity"] == "red"
    g = sc.analyze_athlete(_athlete(), [_row(days_ago=20)], TODAY)
    assert _codes(g) == []
    assert g["status"] == "gray"


def _load_rows(prev_srpe, prev_min, week_srpe, week_min):
    """28 дней: прошлая неделя (8-11 дн. назад) и текущая (0-3 дн. назад) с нагрузкой."""
    rows = []
    for i in range(28):
        s = (i % 3) + 5
        f = ((i + 1) % 3) + 5
        m = ((i + 2) % 3) + 5
        kw = dict(sleep_score=s, fatigue_score=f, muscle_soreness=m,
                  resting_hr=58 + (i % 4), sleep_hours=7.5 + (i % 2) * 0.5)
        if i in (0, 1, 2, 3):
            kw.update(had_training=1, sRPE_score=week_srpe, training_minutes=week_min)
        elif i in (8, 9, 10, 11):
            kw.update(had_training=1, sRPE_score=prev_srpe, training_minutes=prev_min)
        rows.append(_row(days_ago=i, **kw))
    return rows


def test_load_spike_red_and_yellow_and_acwr():
    red = sc.analyze_athlete(_athlete(), _load_rows(5, 60, 8, 90), TODAY)
    f = next(x for x in red["flags"] if x["code"] == "load_spike")
    assert f["severity"] == "red"
    assert red["stats"]["week_load"] == 2880
    assert red["stats"]["prev_week_load"] == 1200
    assert red["stats"]["acwr"] is not None and red["stats"]["acwr"] > 1.5

    yellow = sc.analyze_athlete(_athlete(), _load_rows(5, 60, 6, 80), TODAY)
    f_y = next(x for x in yellow["flags"] if x["code"] == "load_spike")
    assert f_y["severity"] == "yellow"  # 1920 / 1200 = 1.6

    normal = sc.analyze_athlete(_athlete(), _load_rows(5, 60, 5, 60), TODAY)
    assert "load_spike" not in _codes(normal)


def test_load_not_computed_without_minutes():
    # старые данные: sRPE есть, минут нет — «0 AU» и ложный рост не показываем
    rows = _load_rows(5, None, 8, None)
    r = sc.analyze_athlete(_athlete(), rows, TODAY)
    assert "load_spike" not in _codes(r)
    assert r["stats"]["week_load"] is None
    assert r["stats"]["prev_week_load"] is None


def test_watch_mismatch_and_uncovered_days():
    rows = [
        _row(days_ago=1, sleep_score=6, sleep_hours=8.0, resting_hr=60,
             fatigue_score=6, muscle_soreness=6, readiness=8),
        _row(days_ago=0, sleep_score=6, sleep_hours=8.0, resting_hr=62,
             fatigue_score=5, muscle_soreness=5, readiness=8),
    ]
    watch = [
        {"athlete_id": 1, "record_date": (TODAY - timedelta(days=1)).isoformat(),
         "sleep_hours": 5.5, "resting_hr": 75, "steps": 5000, "hrv": 50},
        {"athlete_id": 1, "record_date": TODAY.isoformat(),
         "sleep_hours": 8.0, "resting_hr": 62, "steps": 5000, "hrv": 50},
        {"athlete_id": 1, "record_date": (TODAY - timedelta(days=2)).isoformat(),
         "sleep_hours": 7.0, "resting_hr": 60, "steps": 4000, "hrv": 50},
        {"athlete_id": 1, "record_date": (TODAY - timedelta(days=3)).isoformat(),
         "sleep_hours": 7.0, "resting_hr": 60, "steps": 4000, "hrv": 50},
    ]
    r = sc.analyze_athlete(_athlete(), rows, TODAY, watch)
    codes = _codes(r)
    assert "watch_sleep_mismatch" in codes
    assert "watch_rhr_mismatch" in codes
    assert "watch_without_survey" in codes
    assert r["status"] == "yellow"


# ==================== экраны ====================

def _many_reports():
    athletes = []
    rows = []
    for i in range(1, 6):
        athletes.append(_athlete(i, f"Красный {i:02d}"))
        rows.append(_row(days_ago=0, aid=i, resting_hr=220))
    for i in range(6, 11):
        athletes.append(_athlete(i, f"Жёлтый {i:02d}"))
        rows.append(_row(days_ago=0, aid=i, sleep_score=6, sleep_hours=5.0))
    athletes.append(_athlete(11, "Зелёный"))
    rows.append(_row(days_ago=0, aid=11, sleep_score=6, sleep_hours=7.5, resting_hr=60))
    athletes.append(_athlete(12, "Серый"))
    return sc.build_reports(athletes, rows, [], TODAY)


def test_overview_sorting_pagination_and_buttons():
    reports = _many_reports()
    statuses = [r["status"] for r in reports]
    assert statuses[:5] == ["red"] * 5
    assert statuses[5:10] == ["yellow"] * 5
    assert statuses[10:] == ["green", "gray"]

    text0, btns0 = sc.render_overview(reports, TODAY, page=0, page_size=8)
    assert "требуют разбора: 5" in text0
    assert "Красный 01" in text0 and "Жёлтый 06" in text0
    assert "Жёлтый 09" not in text0  # вторая страница
    assert "Страница 1/2" in text0
    assert any(cb == "sup_athlete_1" for row in btns0 for _l, cb in row)
    assert any(cb == "sup_page_1" for row in btns0 for _l, cb in row)
    assert any(cb == "main_menu" for row in btns0 for _l, cb in row)

    text1, btns1 = sc.render_overview(reports, TODAY, page=1, page_size=8)
    assert "Жёлтый 09" in text1 and "Жёлтый 10" in text1
    assert "Красный 01" not in text1
    assert any(cb == "sup_page_0" for row in btns1 for _l, cb in row)
    assert "Зелёный" in text0  # зелёные видны на обеих страницах
    assert "Серый" in text0


def test_overview_empty_state():
    reports = sc.build_reports(
        [_athlete(1, "Чистый")], _clean_rows(aid=1), [], TODAY)
    text, buttons = sc.render_overview(reports, TODAY)
    assert "Подозрительных данных не найдено" in text
    assert not any(cb.startswith("sup_athlete_") for row in buttons for _l, cb in row)
    assert any(cb == "main_menu" for row in buttons for _l, cb in row)


def test_render_athlete_detail_and_gray():
    rep = sc.analyze_athlete(
        _athlete(7, "Иванов Иван"),
        [_row(days_ago=0, aid=7, resting_hr=220, sleep_score=6, sleep_hours=5.0)],
        TODAY)
    text, buttons = sc.render_athlete(rep, TODAY)
    assert "Допконтроль: Иванов Иван" in text
    assert "ЧСС 220" in text
    assert "Сигналы" in text
    assert "Последние дни" in text
    cbs = [cb for row in buttons for _l, cb in row]
    assert "sup_athlete_7" in cbs and "sup_report" in cbs and "main_menu" in cbs

    gray = sc.analyze_athlete(_athlete(8, "Нет Данных"), [], TODAY)
    gtext, gbuttons = sc.render_athlete(gray, TODAY)
    assert "Нет Данных" in gtext
    assert "оценивать нечего" in gtext
    assert any(cb == "sup_report" for row in gbuttons for _l, cb in row)


# ==================== БД ====================

def test_db_migration_and_save_survey_new_fields(tmp_path):
    db = Database(db_path=str(tmp_path / "sup.db"))
    cols = {r["name"] for r in db.conn.execute("PRAGMA table_info(daily_wellness)")}
    assert {"training_minutes", "survey_duration_sec"} <= cols
    db.register_athlete(555, "u", "Поле Поле", "U17", TEAM_A)
    aid = db.get_athlete_by_telegram_id(555)["id"]
    db.save_survey(aid, {"sleep": 6, "fatigue": 6, "soreness": 6, "hr": 60,
                         "training": 1, "srpe": 7, "sleep_hours": 8.0,
                         "readiness": 8, "training_minutes": 90,
                         "survey_duration_sec": 47, "protocol": "full"})
    rows = db.get_supplementary_wellness([aid], days=7)
    assert len(rows) == 1
    assert rows[0]["training_minutes"] == 90
    assert rows[0]["survey_duration_sec"] == 47
    # повторное сохранение за сегодня обновляет те же поля (UPDATE-ветка)
    db.save_survey(aid, {"sleep": 6, "fatigue": 6, "soreness": 6, "hr": 62,
                         "training": 1, "srpe": 8, "sleep_hours": 7.0,
                         "readiness": 7, "training_minutes": 120,
                         "survey_duration_sec": 55, "protocol": "full"})
    rows = db.get_supplementary_wellness([aid], days=7)
    assert len(rows) == 1
    assert rows[0]["training_minutes"] == 120
    assert rows[0]["survey_duration_sec"] == 55
    assert rows[0]["resting_hr"] == 62


def test_db_supplementary_empty_and_watch(tmp_path):
    db = Database(db_path=str(tmp_path / "sup2.db"))
    assert db.get_supplementary_wellness([], days=7) == []
    assert db.get_supplementary_watch([], days=7) == []
    db.register_athlete(556, "u2", "Часы Часов", "U17", TEAM_A)
    aid = db.get_athlete_by_telegram_id(556)["id"]
    db.save_watch_data(aid, {"💓 Пульс": 58, "heart_rate": 66, "😴 Сон": 7.5,
                             "🏃 Шаги": 9000, "📊 HRV": 55}, record_date=TODAY)
    w = db.get_supplementary_watch([aid], days=7, today=TODAY)
    assert len(w) == 1 and w[0]["sleep_hours"] == 7.5 and w[0]["resting_hr"] == 58


# ==================== обработчики и scope ====================

class FakeQ:
    def __init__(self, data="sup_report"):
        self.data = data
        self.answers = []
        self.edits = []

    async def answer(self, *a, **k):
        if self.answers:
            raise BadRequest("Query is already answered")
        self.answers.append((a, k))

    async def edit_message_text(self, text, **kw):
        self.edits.append((text, kw))


def _bot_obj(db):
    from bot import SportHealthBot
    obj = object.__new__(SportHealthBot)
    obj.db = db
    obj.rate_limiter = defaultdict(list)
    return obj


def _sup_update(uid, data):
    q = FakeQ(data)
    return SimpleNamespace(callback_query=q,
                           effective_user=SimpleNamespace(id=uid),
                           message=None), q


def _sup_seed(tmp_path):
    db = Database(db_path=str(tmp_path / "sup_scope.db"))
    db.register_athlete(101, "a1", "Первый Спортсмен", "U17", TEAM_A)
    db.register_athlete(201, "a2", "Второй Спортсмен", "U17", TEAM_B)
    a1 = db.get_athlete_by_telegram_id(101)["id"]
    a2 = db.get_athlete_by_telegram_id(201)["id"]
    db.save_survey(a1, {"sleep": 6, "fatigue": 6, "soreness": 6, "hr": 220,
                        "readiness": 8, "sleep_hours": 7.5})
    db.save_survey(a2, {"sleep": 6, "fatigue": 5, "soreness": 6, "hr": 58,
                        "readiness": 8, "sleep_hours": 7.5})
    db.set_coach_teams(COACH_A_ID, [TEAM_A])
    return db, a1, a2


def test_handler_overview_scope_trainer_vs_doctor(tmp_path, monkeypatch):
    import bot as bot_module
    monkeypatch.setattr(bot_module, "ADMIN_TELEGRAM_IDS", {DOCTOR_ID})
    db, _a1, _a2 = _sup_seed(tmp_path)
    obj = _bot_obj(db)

    upd, q = _sup_update(COACH_A_ID, "sup_report")
    asyncio.run(obj.show_supplementary_report(upd, None))
    text = q.edits[-1][0]
    assert "Первый Спортсмен" in text
    assert "Второй Спортсмен" not in text
    cbs = [b.callback_data for row in q.edits[-1][1]["reply_markup"].inline_keyboard
           for b in row]
    assert "sup_athlete_%d" % _a1 in cbs
    assert "sup_athlete_%d" % _a2 not in cbs

    upd, q = _sup_update(DOCTOR_ID, "sup_report")
    asyncio.run(obj.show_supplementary_report(upd, None))
    text_d = q.edits[-1][0]
    assert "Первый Спортсмен" in text_d and "Второй Спортсмен" in text_d


def test_handler_detail_scope_denied_for_other_team(tmp_path, monkeypatch):
    import bot as bot_module
    monkeypatch.setattr(bot_module, "ADMIN_TELEGRAM_IDS", {DOCTOR_ID})
    db, a1, a2 = _sup_seed(tmp_path)
    obj = _bot_obj(db)

    upd, q = _sup_update(COACH_A_ID, f"sup_athlete_{a2}")
    asyncio.run(obj.show_supplementary_athlete(upd, None, a2))
    assert "Нет доступа" in q.edits[-1][0]

    upd, q = _sup_update(COACH_A_ID, f"sup_athlete_{a1}")
    asyncio.run(obj.show_supplementary_athlete(upd, None, a1))
    assert "Первый Спортсмен" in q.edits[-1][0]
    assert "ЧСС 220" in q.edits[-1][0]

    upd, q = _sup_update(DOCTOR_ID, f"sup_athlete_{a2}")
    asyncio.run(obj.show_supplementary_athlete(upd, None, a2))
    assert "Второй Спортсмен" in q.edits[-1][0]


def test_handler_denied_for_plain_athlete(tmp_path, monkeypatch):
    import bot as bot_module
    monkeypatch.setattr(bot_module, "ADMIN_TELEGRAM_IDS", {DOCTOR_ID})
    db, a1, _a2 = _sup_seed(tmp_path)
    obj = _bot_obj(db)
    upd, q = _sup_update(101, "sup_report")
    asyncio.run(obj.show_supplementary_report(upd, None))
    assert "Нет доступа" in q.edits[-1][0]


# ==================== опрос: минуты и время прохождения ====================

class _FakeMsg:
    def __init__(self):
        self.replies = []

    async def reply_text(self, text, **kw):
        self.replies.append(text)


def test_survey_srpe_then_minutes_text(monkeypatch):
    """После sRPE спрашиваем минуты; валидация 5..360; затем маршрутизация."""
    from bot import SportHealthBot
    import tempfile, os
    tmp = tempfile.mkdtemp()
    db = Database(db_path=os.path.join(tmp, "flow.db"))
    db.register_athlete(777, "flow", "Поток Тестов", "U17", TEAM_A)
    ath = db.get_athlete_by_telegram_id(777)

    obj = object.__new__(SportHealthBot)
    obj.db = db
    obj.rate_limiter = defaultdict(list)
    obj.user_states = {777: {"step": "survey_srpe", "data": {"athlete": ath}}}
    obj._state_ttl = 3600
    obj.check_rate_limit = lambda uid: True
    routed = []

    async def _route(update, ctx, user_id, state):
        routed.append(dict(state["data"]))

    obj._route_after_survey = _route
    monkeypatch.setattr(obj, "clear_state", lambda uid: None)

    ctx = SimpleNamespace(user_data={})

    def _mk(text):
        msg = _FakeMsg()
        upd = SimpleNamespace(effective_user=SimpleNamespace(id=777),
                              message=msg, callback_query=None,
                              _text=text)
        return upd, msg

    # 1) sRPE=7 → шаг survey_minutes, просим минуты
    upd, msg = _mk("7")
    upd.message.text = "7"
    asyncio.run(obj.handle_text(upd, ctx))
    assert obj.user_states[777]["step"] == "survey_minutes"
    assert obj.user_states[777]["data"]["sRPE_score"] == 7
    assert any("длилась тренировка" in t.lower() for t in msg.replies)
    assert routed == []

    # 2) неверное значение — не пускаем дальше
    upd, msg = _mk("3")
    upd.message.text = "3"
    asyncio.run(obj.handle_text(upd, ctx))
    assert routed == []
    assert any("от 5 до 360" in t for t in msg.replies)
    assert obj.user_states[777]["step"] == "survey_minutes"

    # 3) 90 минут → сохраняем и идём дальше
    upd, msg = _mk("90")
    upd.message.text = "90"
    asyncio.run(obj.handle_text(upd, ctx))
    assert len(routed) == 1
    assert routed[0]["training_minutes"] == 90
    assert routed[0]["sRPE_score"] == 7


class _FinishBot(SurveyMixin):
    def __init__(self, db):
        self.db = db

    def kb(self, rows):
        return rows

    def _doctor_recs(self, data, age_group, athlete_id=None):
        return ""

    def _full_access_ids(self):
        return []

    def clear_state(self, uid):
        pass


class _Src:
    def __init__(self):
        self.texts = []

    async def edit_message_text(self, text, **kw):
        self.texts.append(text)


def test_finish_survey_saves_duration_and_minutes(tmp_path):
    db = Database(db_path=str(tmp_path / "finish.db"))
    db.register_athlete(888, "fin", "Финиш Тестов", "U17", TEAM_A)
    ath = db.get_athlete_by_telegram_id(888)
    bot = _FinishBot(db)
    state = {
        "step": "complaint_text_input",
        "data": {
            "athlete": ath, "sleep_score": 6, "sleep_hours": 7.5,
            "readiness": 8, "fatigue_score": 6, "muscle_soreness": 6,
            "pain_nrs": 0, "pain_location": "", "pain_on_game": 0,
            "illness_flag": "", "analgesics": 0, "resting_hr": 60,
            "had_training": 1, "sRPE_score": 7, "training_minutes": 90,
            "complaints": "", "_started_ts": time.time() - 42,
        },
    }
    asyncio.run(bot._finish_survey(_Src(), 888, state))
    rows = db.get_supplementary_wellness([ath["id"]], days=7)
    assert len(rows) == 1
    assert rows[0]["training_minutes"] == 90
    assert 40 <= rows[0]["survey_duration_sec"] <= 45
