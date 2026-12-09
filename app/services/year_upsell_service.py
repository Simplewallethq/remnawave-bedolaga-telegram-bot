"""A/B «год вместо месяца» (только Telegram-бот).

Новый пользователь при регистрации в боте с вероятностью YEAR_UPSELL_PERCENT
попадает в группу `year_screen` (иначе `control`); группа липкая и хранится в
`users.year_upsell_variant`. Копикеты в тест не попадают (NULL).

Группа `year_screen` при покупке с нуля (нет активной подписки) по нажатию
«1 мес» в списке периодов видит вместо счёта экран «Год {тариф} за N ₽ вместо
…» с кнопками «Взять год» / «Оставить 1 месяц» / «Назад». Скидочная цена года
(YEAR_PRICES_KOPEKS) действует только с этого экрана: в списке периодов год
стоит по прайсу. Покупка с экрана несёт тег `:yu` в колбэках и
`offer_type=year_upsell` в intent-корзине.

Всё пишется в `year_upsell_events`: shown / year / month / back, а у покупки
года с экрана — purchase с transaction_id.
"""

from __future__ import annotations

import logging
import random
from typing import Any, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.branding.context import brand_for_interaction
from app.config import settings
from app.database.models import YearUpsellEvent
from app.utils.bot_registry import is_copycat_user

logger = logging.getLogger(__name__)

VARIANT_CONTROL = "control"
VARIANT_SCREEN = "year_screen"

MONTH_PERIOD_DAYS = 30
YEAR_PERIOD_DAYS = 360

# Цена года с экрана, коп. Тарифы без цены здесь экран не получают.
YEAR_PRICES_KOPEKS = {
    "solo": 99000,
    "plus": 129000,
    "pro": 169000,
}

# offer_type в intent-корзине и тег в колбэках tariff_buy / tariff_balance / dip_inv.
OFFER_TYPE = "year_upsell"
CALLBACK_TAG = "yu"
# Тег «месяц уже подтверждён»: tariff_buy:{plan}:30:m не показывает экран повторно.
MONTH_CONFIRMED_TAG = "m"

ACTION_SHOWN = "shown"
ACTION_YEAR = "year"
ACTION_MONTH = "month"
ACTION_BACK = "back"
ACTION_PURCHASE = "purchase"


def assign_variant(user: Any) -> Optional[str]:
    """Назначает группу новому пользователю бота. None — вне теста.

    Только устанавливает поле, коммит — на вызывающем.
    """
    if not settings.is_year_upsell_enabled():
        return None
    if is_copycat_user(user):
        return None
    percent = settings.get_year_upsell_percent()
    variant = VARIANT_SCREEN if random.random() * 100 < percent else VARIANT_CONTROL
    user.year_upsell_variant = variant
    logger.info(
        "🧪 A/B «год вместо месяца»: пользователь %s → %s (percent=%s)",
        getattr(user, "telegram_id", None),
        variant,
        percent,
    )
    return variant


def is_screen_variant(user: Any) -> bool:
    return getattr(user, "year_upsell_variant", None) == VARIANT_SCREEN


def year_price_kopeks(plan_code: Optional[str]) -> Optional[int]:
    return YEAR_PRICES_KOPEKS.get((plan_code or "").lower())


def screen_enabled_for(user: Any, plan_code: Optional[str]) -> bool:
    """Показывать ли экран (без проверки подписки и цен — это на вызывающем)."""
    if not user or not settings.is_year_upsell_enabled():
        return False
    if not is_screen_variant(user):
        return False
    if year_price_kopeks(plan_code) is None:
        return False
    # Воронка основного бренда: в витрине экран не показываем.
    return not brand_for_interaction(user).is_copycat


def year_offer_price(user: Any, plan_code: Optional[str]) -> Optional[int]:
    """Цена года для покупки с экрана (колбэк с тегом `yu`).

    Флаг включения не проверяем: счёт, выставленный до выключения теста,
    должен оплачиваться по той цене, что была на экране.
    """
    if not is_screen_variant(user):
        return None
    return year_price_kopeks(plan_code)


def _session_factory():
    from app.database.database import AsyncSessionLocal

    return AsyncSessionLocal()


async def log_event(
    db: AsyncSession,
    user: Any,
    action: str,
    plan_code: str,
    *,
    month_price_kopeks: Optional[int] = None,
    year_price_kopeks: Optional[int] = None,
    full_year_price_kopeks: Optional[int] = None,
    transaction_id: Optional[int] = None,
) -> None:
    """Пишет событие теста. Best-effort: сбой записи не ломает покупку.

    Пишем в отдельной сессии: коммит/откат журнала не трогает сессию
    обработчика (`db` оставлен в сигнатуре для единообразия вызовов).
    """
    try:
        async with _session_factory() as session:
            session.add(
                YearUpsellEvent(
                    user_id=user.id,
                    variant=getattr(user, "year_upsell_variant", None),
                    action=action,
                    plan_code=(plan_code or "").lower(),
                    month_price_kopeks=month_price_kopeks,
                    year_price_kopeks=year_price_kopeks,
                    full_year_price_kopeks=full_year_price_kopeks,
                    transaction_id=transaction_id,
                )
            )
            await session.commit()
    except Exception as error:
        logger.warning(
            "A/B «год вместо месяца»: не записано событие %s для %s: %s",
            action,
            getattr(user, "telegram_id", None),
            error,
        )


async def record_purchase(
    db: AsyncSession,
    user: Any,
    plan_code: str,
    *,
    price_kopeks: int,
    transaction_id: Optional[int],
) -> None:
    """Пометка, что год куплен с экрана. Идемпотентно по transaction_id."""
    if transaction_id:
        try:
            async with _session_factory() as session:
                existing = await session.execute(
                    select(YearUpsellEvent.id).where(
                        YearUpsellEvent.transaction_id == transaction_id,
                        YearUpsellEvent.action == ACTION_PURCHASE,
                    )
                )
                if existing.first() is not None:
                    return
        except Exception as error:
            logger.warning("A/B «год вместо месяца»: проверка покупки %s: %s", transaction_id, error)
    await log_event(
        db,
        user,
        ACTION_PURCHASE,
        plan_code,
        year_price_kopeks=price_kopeks,
        transaction_id=transaction_id,
    )


def format_rub(amount_kopeks: int) -> str:
    """99000 → «990», 144000 → «1 440» (неразрывный пробел)."""
    rubles = int(round(amount_kopeks / 100))
    return f"{rubles:,}".replace(",", " ")


def per_month_rub(year_kopeks: int) -> str:
    """Цена года в месяц с округлением вверх от половины: 990 → 83."""
    return format_rub(int(year_kopeks / 12 / 100 + 0.5) * 100)
