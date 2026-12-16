# -*- coding: utf-8 -*-
"""Кнопки контакта врача со спортсменом.

Если у спортсмена есть публичный username, прямая кнопка ведёт на
https://t.me/<username> — это открывает обычную личку. Без username
остаётся deep-link tg://user?id=, который Telegram открывает только при
общем чате/контакте (приватность). Релей «Через бота» (callback
reply_athlete_<id> → _admin_reply_start в bot.py) остаётся запасным и
работает всегда, пока спортсмен не заблокировал бота.
"""
from telegram import InlineKeyboardButton


def contact_row(athlete):
    """Строка кнопок для врача: 💬 прямая ссылка + 📩 через бота.

    Возвращает None, если id/telegram_id нет — писать всё равно некому.
    """
    if not athlete:
        return None
    athlete_id = athlete.get("id")
    tg_id = athlete.get("telegram_id")
    if not athlete_id or not tg_id:
        return None
    name = athlete.get("full_name", "?")
    username = (athlete.get("username") or "").strip().lstrip("@")
    if username:
        direct_url = f"https://t.me/{username}"
    else:
        direct_url = f"tg://user?id={tg_id}"
    return [
        InlineKeyboardButton(f"💬 Написать: {name}", url=direct_url),
        InlineKeyboardButton("📩 Через бота", callback_data=f"reply_athlete_{athlete_id}"),
    ]
