"""Кибер-понедельник 30.11.2026: 3 месяца = 6 месяцев в Лето, зеркалах и копикетах.

Сегмент: юзеры без действующей платной подписки — без подписки, на триале или
с истёкшей подпиской. В Лето и зеркалах только когорта new (у legacy другие
цены, как и в рассылке «Чёрная пятница»), в копикетах — все. Партнёрские
подписки и юзеры без Telegram не участвуют.

Цена 3 месяцев не меняется (своя у Лето и у схемы копикета), к сроку
добавляется ещё 90 дней. Подарок
решается в момент списания: счёт, оплаченный после CYBER_MONDAY_UNTIL, идёт
без подарка. Покупки с подарком помечены в описании транзакции (`MARK`),
по нему их и считать.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from app.config import settings
from app.database.models import SubscriptionStatus

PERIOD_DAYS = 90
BONUS_DAYS = 90
MARK = "Кибер-понедельник"
TITLE = "🎁 <b>Кибер-понедельник:</b> платишь за 3 месяца — получаешь 6. Только сегодня до 23:59 МСК"
CHECKOUT_NOTE = "🎁 +3 месяца в подарок, если оплатить сегодня до 23:59 МСК."


def _parse_utc(raw) -> Optional[datetime]:
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(str(raw))
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def is_running(now: Optional[datetime] = None) -> bool:
    """Акция идёт: до CYBER_MONDAY_UNTIL (naive = UTC); пустое значение — выключено."""
    until = _parse_utc(getattr(settings, "CYBER_MONDAY_UNTIL", None))
    if until is None:
        return False
    now = now or datetime.utcnow()
    start = _parse_utc(getattr(settings, "CYBER_MONDAY_FROM", None))
    if start is not None and now < start:
        return False
    return now < until


def _is_trial_like(subscription) -> bool:
    return bool(
        getattr(subscription, "is_trial", False) or getattr(subscription, "is_paid_trial", False)
    )


def in_segment(user, subscription, now: Optional[datetime] = None) -> bool:
    """Юзер из сегмента акции. `subscription` передаётся явно: у db_user она
    может быть не загружена, а ленивая загрузка в async падает."""
    if user is None or getattr(user, "telegram_id", None) is None:
        return False

    from app.utils.bot_registry import is_copycat_user

    if not is_copycat_user(user):
        from app.services.plan_pricing_service import resolve_pricing_cohort

        if resolve_pricing_cohort(user) == "legacy":
            return False

    if subscription is None:
        return True
    if getattr(subscription, "is_partner", False):
        return False
    if _is_trial_like(subscription):
        return True

    now = now or datetime.utcnow()
    end_date = getattr(subscription, "end_date", None)
    is_active = (
        getattr(subscription, "status", None)
        in (SubscriptionStatus.ACTIVE.value, SubscriptionStatus.TRIAL.value)
        and end_date is not None
        and end_date > now
    )
    return not is_active


def offer_for(user, now: Optional[datetime] = None) -> bool:
    """Показывать ли юзеру акцию в боте (кнопка «3+3», строка в шапке)."""
    now = now or datetime.utcnow()
    if not is_running(now):
        return False
    return in_segment(user, getattr(user, "subscription", None), now)


def bonus_days(user, subscription, period_days: int, now: Optional[datetime] = None) -> int:
    """Сколько дней добавить в подарок к покупке `period_days` прямо сейчас."""
    if period_days != PERIOD_DAYS:
        return 0
    now = now or datetime.utcnow()
    if not is_running(now) or not in_segment(user, subscription, now):
        return 0
    return BONUS_DAYS


def gift_description(description: str) -> str:
    return f"{description} + 3 мес в подарок ({MARK})"


def is_gift_transaction(transaction) -> bool:
    return MARK in (getattr(transaction, "description", None) or "")


def success_note(end_date) -> str:
    from app.utils.success_notifications import format_success_date

    return (
        f"🎁 <b>Кибер-понедельник:</b> +3 месяца в подарок. "
        f"Подписка действует до {format_success_date(end_date)}."
    )
