# -*- coding: utf-8 -*-
"""Миксин «🧪 Допконтроль»: экраны тренера/врача (проверка данных и нагрузки)."""
import asyncio
import logging
from datetime import date

from telegram.error import BadRequest

from supplementary_control import (
    HISTORY_DAYS, build_reports, render_athlete, render_overview,
)

logger = logging.getLogger(__name__)


class SupplementaryMixin:
    """Экраны «Допконтроль» (роль coach/full гейтится в access_control + здесь)."""

    def _sup_build_reports(self, user_id, today):
        """Scope: только спортсмены команд пользователя (_scoped_athletes)."""
        scoped = self._scoped_athletes(user_id)
        ids = [a["id"] for a in scoped]
        if not ids:
            return []
        rows = self.db.get_supplementary_wellness(ids, days=HISTORY_DAYS, today=today)
        watch = self.db.get_supplementary_watch(ids, days=HISTORY_DAYS, today=today)
        return build_reports(scoped, rows, watch, today)

    async def _sup_send(self, update, text, buttons):
        markup = self.kb(buttons)
        q = getattr(update, "callback_query", None)
        try:
            if q:
                await q.edit_message_text(text, reply_markup=markup, parse_mode="Markdown")
            else:
                await update.message.reply_text(text, reply_markup=markup, parse_mode="Markdown")
        except BadRequest as e:
            if "not modified" not in str(e).lower():
                raise

    async def show_supplementary_report(self, update, ctx, page: int = 0):
        user_id = update.effective_user.id
        if not self._is_admin_or_coach(user_id):
            logger.warning(f"Access denied (sup_report): user {user_id}")
            await self._sup_send(update, "⛔ Нет доступа",
                                 [[("🏠 Главное меню", "main_menu")]])
            return
        today = date.today()
        reports = await asyncio.to_thread(self._sup_build_reports, user_id, today)
        text, buttons = render_overview(reports, today, page=page)
        await self._sup_send(update, text, buttons)

    async def show_supplementary_athlete(self, update, ctx, athlete_id: int):
        user_id = update.effective_user.id
        if not self._is_admin_or_coach(user_id):
            logger.warning(f"Access denied (sup_athlete_): user {user_id}, athlete {athlete_id}")
            await self._sup_send(update, "⛔ Нет доступа",
                                 [[("🏠 Главное меню", "main_menu")]])
            return
        # Scope: тренер видит только спортсменов своих активных команд.
        scoped = self._scoped_athletes(user_id)
        athlete = next((a for a in scoped if a.get("id") == athlete_id), None)
        if athlete is None:
            logger.warning(f"Access denied (scope sup_athlete_): user {user_id}, athlete {athlete_id}")
            await self._sup_send(update, "⛔ Нет доступа",
                                 [[("🔙 К списку", "sup_report")],
                                  [("🏠 Главное меню", "main_menu")]])
            return
        today = date.today()
        rows = await asyncio.to_thread(
            self.db.get_supplementary_wellness, [athlete_id], HISTORY_DAYS, today)
        watch = await asyncio.to_thread(
            self.db.get_supplementary_watch, [athlete_id], HISTORY_DAYS, today)
        report = build_reports([athlete], rows, watch, today)[0]
        text, buttons = render_athlete(report, today)
        await self._sup_send(update, text, buttons)
