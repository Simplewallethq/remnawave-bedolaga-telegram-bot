"""A/B «автоплатеж Platega на продлении 1 и 3 месяцев» (Trello #159).

Только Leto (основной бот и его зеркала letovpnN), копикеты мимо. Когда
человек продлевает текущий тариф на 1 или 3 месяца, на счёте ему делят группу
(липкая, `users.renewal_autopay_variant`): `autopay` или `control`.

* Обе группы платят разово через Platega мимо распределения по платёжкам
  (если Platega не выставила счёт — как обычно, через роутер).
* Группа `autopay` видит под «Оплатить разово – 290 ₽» кнопку
  «Автоплатеж – 270 ₽ (−20 ₽)». По нажатию создаём в Platega подписку
  (`interval` 3 = месяц, `intervalCount` 1 или 3) на цену со скидкой плюс
  выделенный IP, если он продлевается. Первый платёж — привязка — продлевает
  тариф сразу, дальше Platega списывает сама раз в период.
* Каждое списание зачисляется на баланс и тут же уходит на продление по
  закреплённой цене (`offer_type=renewal_autopay`). Баланс человека не
  трогаем: списываем всегда полную цену со скидкой.
* Сменил тариф, срок или состав IP — отключаем автоплатеж и пишем, как
  подключить заново. Старую сумму молча не оставляем.
* Перед списанием предупреждаем: за день (месяц), за 3 дня и за день
  (3 месяца). Списание не прошло — подписка в Platega умирает (PAST_DUE),
  пишем человеку, что можно продлить разово.

Журнал — `renewal_autopay_events` (см. модель RenewalAutopayEvent).
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta
from typing import Any, Dict, Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.models import (
    PlategaPayment,
    PlategaSubscription,
    RenewalAutopayEvent,
    User,
)
from app.utils.bot_registry import bot_for_user, is_copycat_user

logger = logging.getLogger(__name__)

PURPOSE = "renewal"
OFFER_TYPE = "renewal_autopay"

VARIANT_CONTROL = "control"
VARIANT_AUTOPAY = "autopay"

PERIODS = (30, 90)
CALLBACK_PREFIX = "rnap:"
MANAGE_CALLBACK = "subscription_platega_autopay"
RENEW_CALLBACK = "subscription_renew_current"

STATUS_ACTIVE = "SUBSCRIPTION_ACTIVATED"
STATUS_PENDING = "PENDING"

# Ссылка Platega живёт 30 минут; повторно отдаём её не дольше 25.
LINK_REUSE_TTL = timedelta(minutes=25)
REMINDER_LOOP_SECONDS = 15 * 60
REMINDER_NEAR = timedelta(hours=24)
REMINDER_FAR = timedelta(hours=72)

# (тариф, дней, разовая цена) → цена с автоплатежом, коп. Разовая цена в ключе
# задаёт когорту: новая (регистрация с 09.06) и старая аудитория. Если на счёте
# другая цена (оффер, акция, схема цен) — кнопки нет, человек в тест не входит.
AUTOPAY_PRICES_KOPEKS: Dict[tuple, int] = {
    # Новая аудитория
    ("solo", 30, 29000): 27000,
    ("solo", 90, 57000): 53000,
    ("plus", 30, 39000): 36000,
    ("plus", 90, 75000): 70000,
    ("pro", 30, 59000): 55000,
    ("pro", 90, 96000): 89000,
    # Старая аудитория
    ("solo", 30, 22000): 20000,
    ("solo", 90, 60000): 56000,
    ("plus", 30, 29000): 27000,
    ("plus", 90, 81000): 75000,
    ("pro", 30, 39000): 36000,
    ("pro", 90, 108000): 100000,
}

ACTION_SHOWN = "shown"
ACTION_CLICK = "click"
ACTION_LINK = "link"
ACTION_LINK_ERROR = "link_error"
ACTION_CONNECTED = "connected"
ACTION_CHARGE_OK = "charge_ok"
ACTION_CHARGE_FAILED = "charge_failed"
ACTION_CONNECT_FAILED = "connect_failed"
ACTION_LINK_EXPIRED = "link_expired"
ACTION_RENEW_FAILED = "renew_failed"
ACTION_CANCELLED = "cancelled"
ACTION_DISABLED = "disabled"
ACTION_REMINDER = "reminder"
ACTION_PAID_ONCE = "paid_once"
ACTION_PAID_BALANCE = "paid_balance"

_default_bot = None
_reminder_task: Optional[asyncio.Task] = None


# ---------------------------------------------------------------- цены и группы


def autopay_price_kopeks(
    plan_code: Optional[str], period_days: int, base_price_kopeks: Optional[int]
) -> Optional[int]:
    if base_price_kopeks is None:
        return None
    return AUTOPAY_PRICES_KOPEKS.get(
        ((plan_code or "").lower(), int(period_days), int(base_price_kopeks))
    )


def months(period_days: int) -> int:
    return max(1, int(period_days) // 30)


def get_variant(user: Any) -> Optional[str]:
    return getattr(user, "renewal_autopay_variant", None)


def _assign_variant(user: Any) -> str:
    percent = settings.get_renewal_autopay_percent()
    variant = VARIANT_AUTOPAY if random.random() * 100 < percent else VARIANT_CONTROL
    user.renewal_autopay_variant = variant
    logger.info(
        "🧪 A/B автоплатеж на продлении: пользователь %s → %s (percent=%s)",
        getattr(user, "telegram_id", None),
        variant,
        percent,
    )
    return variant


def _is_leto(user: Any) -> bool:
    if is_copycat_user(user):
        return False
    from app.branding.context import brand_for_interaction

    return not brand_for_interaction(user).is_copycat


def _session_factory():
    from app.database.database import AsyncSessionLocal

    return AsyncSessionLocal()


def _payment_service(bot=None):
    from app.services.payment_service import PaymentService

    return PaymentService(bot or _default_bot)


async def get_active_platega_subscription(
    db: AsyncSession, user_id: int
) -> Optional[PlategaSubscription]:
    result = await db.execute(
        select(PlategaSubscription).where(PlategaSubscription.active_user_id == user_id)
    )
    return result.scalar_one_or_none()


async def get_active_autopay(db: AsyncSession, user_id: int) -> Optional[PlategaSubscription]:
    """Подключённый (первый платёж прошёл) автоплатеж на продлении."""
    subscription = await get_active_platega_subscription(db, user_id)
    if (
        subscription is not None
        and subscription.purpose == PURPOSE
        and subscription.status == STATUS_ACTIVE
    ):
        return subscription
    return None


async def has_active_autopay(db: AsyncSession, user_id: int) -> bool:
    return await get_active_autopay(db, user_id) is not None


async def build_checkout_offer(
    db: AsyncSession,
    user: User,
    *,
    plan: Any,
    period_days: int,
    price_kopeks: int,
    base_price_kopeks: Optional[int],
    ip_kopeks: int = 0,
) -> Optional[Dict[str, Any]]:
    """Счёт продления входит в тест? Тогда — описание предложения (и группа).

    None — вне теста: выключено, копикет, не 1/3 мес, на счёте не прайсовая
    цена, Platega не примет сумму или уже подключён рекуррент Platega.
    Назначает группу при первом входе (коммитит db).
    """
    if not settings.is_renewal_autopay_enabled():
        return None
    if int(period_days) not in PERIODS:
        return None
    if not _is_leto(user):
        return None
    if base_price_kopeks is None or int(price_kopeks) != int(base_price_kopeks):
        return None
    autopay = autopay_price_kopeks(getattr(plan, "code", None), period_days, base_price_kopeks)
    if autopay is None:
        return None
    if not settings.is_platega_enabled():
        return None
    ip_kopeks = int(ip_kopeks or 0)
    amount = autopay + ip_kopeks
    if amount % 100:
        return None
    max_kopeks = int(settings.PLATEGA_MAX_AMOUNT_KOPEKS or 0)
    if amount < int(settings.PLATEGA_MIN_AMOUNT_KOPEKS) or (max_kopeks and amount > max_kopeks):
        return None
    existing = await get_active_platega_subscription(db, user.id)
    if existing is not None and existing.status == STATUS_ACTIVE:
        # Уже есть рабочий рекуррент Platega (этот или старое автопополнение).
        return None

    variant = get_variant(user)
    if variant is None:
        variant = _assign_variant(user)
        await db.commit()

    return {
        "variant": variant,
        "plan_id": int(plan.id),
        "plan_code": plan.code,
        "plan_name": getattr(plan, "display_name", None) or plan.code,
        "period_days": int(period_days),
        "price_kopeks": int(base_price_kopeks),
        "autopay_price_kopeks": int(autopay),
        "ip_kopeks": ip_kopeks,
        "amount_kopeks": amount,
        "one_time_kopeks": int(base_price_kopeks) + ip_kopeks,
        "discount_kopeks": int(base_price_kopeks) - int(autopay),
        "callback": f"{CALLBACK_PREFIX}{plan.id}:{int(period_days)}",
    }


def shows_button(offer: Optional[dict]) -> bool:
    return bool(offer) and offer.get("variant") == VARIANT_AUTOPAY


# ---------------------------------------------------------------- тексты


def _rub(kopeks: int) -> str:
    return settings.format_price(int(kopeks))


def pay_once_button_text(texts, amount_kopeks: int) -> str:
    return texts.t("RENEWAL_AUTOPAY_PAY_ONCE_BUTTON", "Оплатить разово – {amount}").format(
        amount=_rub(amount_kopeks)
    )


def autopay_button_text(texts, offer: dict) -> str:
    return texts.t(
        "RENEWAL_AUTOPAY_BUTTON", "Автоплатеж – {amount} (−{discount})"
    ).format(amount=_rub(offer["amount_kopeks"]), discount=_rub(offer["discount_kopeks"]))


def checkout_note(texts, offer: dict) -> str:
    if offer["period_days"] == 90:
        schedule = texts.t(
            "RENEWAL_AUTOPAY_NOTE_SCHEDULE_3M",
            "Списание раз в 3 месяца по СБП, предупредим за 3 дня и за день.",
        )
    else:
        schedule = texts.t(
            "RENEWAL_AUTOPAY_NOTE_SCHEDULE_1M",
            "Списание раз в месяц по СБП, за день предупредим.",
        )
    return "\n".join(
        [
            texts.t(
                "RENEWAL_AUTOPAY_NOTE_PRICE",
                "С автоплатежом дешевле: {amount} вместо {price}, цена закреплена.",
            ).format(amount=_rub(offer["amount_kopeks"]), price=_rub(offer["one_time_kopeks"])),
            schedule,
            texts.t(
                "RENEWAL_AUTOPAY_NOTE_MANAGE",
                "Отключить: Управление подпиской → Автоплатеж.",
            ),
        ]
    )


def period_phrase(texts, period_days: int) -> str:
    if int(period_days) == 90:
        return texts.t("RENEWAL_AUTOPAY_PERIOD_3M", "3 месяца")
    return texts.t("RENEWAL_AUTOPAY_PERIOD_1M", "месяц")


def _fmt_date(value: Optional[datetime], fmt: str = "%d.%m.%Y") -> str:
    if value is None:
        return ""
    from app.utils.timezone import format_local_datetime

    return format_local_datetime(value, fmt)


# ---------------------------------------------------------------- журнал


async def log_event(
    user: Any,
    action: str,
    *,
    variant: Optional[str] = None,
    offer: Optional[dict] = None,
    subscription: Optional[PlategaSubscription] = None,
    amount_kopeks: Optional[int] = None,
    details: Optional[dict] = None,
) -> None:
    """Best-effort запись в отдельной сессии: сбой журнала не ломает оплату."""
    try:
        user_id = user if isinstance(user, int) else user.id
        if variant is None and not isinstance(user, int):
            variant = get_variant(user)
        plan_code = None
        period_days = None
        price = None
        autopay = None
        if offer:
            plan_code = offer.get("plan_code")
            period_days = offer.get("period_days")
            price = offer.get("price_kopeks")
            autopay = offer.get("autopay_price_kopeks")
            if amount_kopeks is None and variant == VARIANT_AUTOPAY:
                amount_kopeks = offer.get("amount_kopeks")
        if subscription is not None:
            period_days = period_days or subscription.period_days
            price = price or subscription.base_price_kopeks
            autopay = autopay or subscription.tariff_price_kopeks
            if amount_kopeks is None:
                amount_kopeks = subscription.amount_kopeks
        async with _session_factory() as session:
            if plan_code is None and subscription is not None and subscription.plan_id:
                from app.database.models import SubscriptionPlan

                plan = await session.get(SubscriptionPlan, subscription.plan_id)
                plan_code = getattr(plan, "code", None)
            session.add(
                RenewalAutopayEvent(
                    user_id=user_id,
                    variant=variant,
                    action=action,
                    plan_code=plan_code,
                    period_days=period_days,
                    price_kopeks=price,
                    autopay_price_kopeks=autopay,
                    amount_kopeks=amount_kopeks,
                    platega_subscription_id=getattr(subscription, "id", None),
                    details=details,
                )
            )
            await session.commit()
    except Exception as error:  # pragma: no cover - журнал не должен ломать оплату
        logger.warning("Не записано событие автоплатежа на продлении %s: %s", action, error)


async def log_manual_renewal(
    user: Any, *, plan_code: Optional[str], period_days: int, price_kopeks: int, action: str
) -> None:
    """Разовое продление участника теста (счётом или с баланса) — для сравнения групп."""
    if get_variant(user) is None or int(period_days) not in PERIODS:
        return
    await log_event(
        user,
        action,
        offer={
            "plan_code": plan_code,
            "period_days": int(period_days),
            "price_kopeks": int(price_kopeks),
        },
        amount_kopeks=int(price_kopeks),
    )


# ---------------------------------------------------------------- подключение


def _description(offer: dict) -> str:
    period = "1 мес" if offer["period_days"] == 30 else "3 мес"
    return f"Автопродление {offer['plan_name']} на {period}"


async def create_autopay_link(
    db: AsyncSession, user: User, offer: dict, *, bot=None
) -> Dict[str, Any]:
    """Создаёт подписку Platega (или отдаёт свежую ссылку той же) → {"url"} | {"error"}."""
    payment_service = _payment_service(bot)
    existing = await get_active_platega_subscription(db, user.id)
    if existing is not None:
        if existing.status == STATUS_ACTIVE:
            return {"error": "already_active"}
        fresh = (
            existing.created_at is not None
            and existing.created_at > datetime.utcnow() - LINK_REUSE_TTL
        )
        if (
            existing.purpose == PURPOSE
            and existing.plan_id == offer["plan_id"]
            and existing.period_days == offer["period_days"]
            and existing.amount_kopeks == offer["amount_kopeks"]
            and existing.redirect_url
            and fresh
        ):
            return {"url": existing.redirect_url, "subscription": existing, "reused": True}
        # Незавершённая заготовка (другая сумма, старая ссылка или старое
        # автопополнение) держит слот — снимаем её.
        cancelled = await payment_service.cancel_platega_subscription(
            db, subscription_id=existing.id, user_id=user.id
        )
        if not cancelled:
            logger.warning(
                "Автоплатеж на продлении: не снята заготовка Platega %s пользователя %s",
                existing.id,
                user.telegram_id,
            )
            return {"error": "pending_not_cancelled"}

    result = await payment_service.create_platega_subscription(
        db,
        user_id=user.id,
        amount_kopeks=offer["amount_kopeks"],
        description=_description(offer),
        interval_count=months(offer["period_days"]),
        extra_fields={
            "purpose": PURPOSE,
            "plan_id": offer["plan_id"],
            "period_days": offer["period_days"],
            "tariff_price_kopeks": offer["autopay_price_kopeks"],
            "dedicated_ip_kopeks": offer["ip_kopeks"],
            "base_price_kopeks": offer["price_kopeks"],
        },
    )
    if not result or result.get("already_exists") or not result.get("redirect_url"):
        return {"error": "create_failed"}
    return {"url": result["redirect_url"], "subscription": result["subscription"], "reused": False}


# ---------------------------------------------------------------- списания


async def _ip_renews(db: AsyncSession, user_id: int) -> bool:
    from app.database.models import DedicatedIpSlot
    from app.services import dedicated_ip_service

    slot = await dedicated_ip_service.get_user_slot(db, user_id)
    return bool(
        slot is not None and slot.status == DedicatedIpSlot.STATUS_ACTIVE and slot.autorenew
    )


async def _paid_charges(db: AsyncSession, subscription_id: int, *, exclude_id: Optional[int] = None) -> int:
    query = select(func.count(PlategaPayment.id)).where(
        PlategaPayment.subscription_id == subscription_id,
        PlategaPayment.is_paid.is_(True),
    )
    if exclude_id is not None:
        query = query.where(PlategaPayment.id != exclude_id)
    return int((await db.execute(query)).scalar() or 0)


async def locked_price(db: AsyncSession, cart_data: dict) -> Optional[int]:
    """Цена тарифа из подписки Platega, к которой привязано списание."""
    try:
        subscription_id = int(cart_data.get("renewal_autopay_subscription_id") or 0)
    except (TypeError, ValueError):
        return None
    if subscription_id <= 0:
        return None
    subscription = await db.get(PlategaSubscription, subscription_id)
    if (
        subscription is None
        or subscription.purpose != PURPOSE
        or subscription.plan_id != int(cart_data.get("plan_id") or 0)
        or subscription.period_days != int(cart_data.get("period_days") or 0)
    ):
        return None
    return subscription.tariff_price_kopeks


def _keyboard(texts, *rows) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=text, callback_data=data)] for text, data in rows]
    )


async def _send(bot, user: Any, text: str, keyboard: Optional[InlineKeyboardMarkup] = None) -> bool:
    bot = bot_for_user(user, bot or _default_bot)
    if bot is None or not getattr(user, "telegram_id", None):
        return False
    from app.branding.context import use_brand_for_user

    try:
        with use_brand_for_user(user):
            await bot.send_message(
                user.telegram_id, text, reply_markup=keyboard, parse_mode="HTML"
            )
        return True
    except Exception as error:
        logger.warning(
            "Автоплатеж на продлении: не отправлено сообщение %s: %s",
            getattr(user, "telegram_id", None),
            error,
        )
        return False


async def handle_paid_charge(db: AsyncSession, user: User, payment: Any, *, bot=None) -> bool:
    """Успешное списание Platega уже зачислено на баланс: продлеваем тариф.

    False — списание не от автоплатежа на продлении (старое автопополнение).
    """
    subscription_id = getattr(payment, "subscription_id", None)
    if not subscription_id:
        return False
    subscription = await db.get(PlategaSubscription, subscription_id)
    if subscription is None or subscription.purpose != PURPOSE:
        return False

    from app.localization.texts import get_texts
    from app.services.subscription_auto_purchase_service import _auto_tariff_purchase

    first = await _paid_charges(db, subscription.id, exclude_id=payment.id) == 0
    include_ip = bool(subscription.dedicated_ip_kopeks) and await _ip_renews(db, user.id)
    cart_data = {
        "cart_mode": "tariff",
        "tariff_op": "renew",
        "plan_id": subscription.plan_id,
        "period_days": subscription.period_days,
        "total_price": subscription.tariff_price_kopeks,
        "offer_type": OFFER_TYPE,
        "price_override_kopeks": subscription.tariff_price_kopeks,
        "renewal_autopay_subscription_id": subscription.id,
    }
    if include_ip:
        cart_data["dedicated_ip"] = True
        cart_data["dedicated_ip_kopeks"] = subscription.dedicated_ip_kopeks

    try:
        renewed = await _auto_tariff_purchase(db, user, cart_data, bot=None)
    except Exception as error:  # pragma: no cover - деньги уже на балансе
        logger.error(
            "Автоплатеж на продлении: ошибка продления пользователя %s: %s",
            user.telegram_id,
            error,
            exc_info=True,
        )
        renewed = False

    await db.refresh(user)
    await db.refresh(subscription)
    texts = get_texts(getattr(user, "language", None) or settings.DEFAULT_LANGUAGE)
    from app.database.crud.user import get_user_by_id
    from app.services.plan_pricing_service import get_plan_by_id

    fresh_user = await get_user_by_id(db, user.id) or user
    plan = await get_plan_by_id(db, subscription.plan_id) if subscription.plan_id else None
    plan_name = getattr(plan, "display_name", None) or getattr(plan, "code", "") or ""
    tariff = getattr(fresh_user, "subscription", None)
    details = {"payment_id": payment.id, "first": first, "ip": include_ip}

    if renewed:
        await log_event(
            fresh_user,
            ACTION_CONNECTED if first else ACTION_CHARGE_OK,
            subscription=subscription,
            amount_kopeks=payment.amount_kopeks,
            details=details,
        )
        end_date = _fmt_date(getattr(tariff, "end_date", None))
        next_charge = _fmt_date(subscription.next_charge_at)
        if first:
            text = texts.t(
                "RENEWAL_AUTOPAY_CONNECTED",
                "✅ Автоплатеж подключён, {plan} продлён до {end_date}.\n\n"
                "Следующее списание {next_date} — {amount}, заранее предупредим.\n"
                "Отключить: Управление подпиской → Автоплатеж.",
            )
        else:
            text = texts.t(
                "RENEWAL_AUTOPAY_CHARGED",
                "✅ Списали {amount} по автоплатежу, {plan} продлён до {end_date}.\n\n"
                "Следующее списание {next_date}.",
            )
        text = text.format(
            plan=plan_name,
            end_date=end_date,
            next_date=next_charge or "—",
            amount=_rub(subscription.amount_kopeks),
        )
        await _send(
            bot,
            fresh_user,
            text,
            _keyboard(
                texts,
                (texts.t("MY_SUBSCRIPTION_BUTTON", "📱 Моя подписка"), "subscription"),
                (texts.t("RENEWAL_AUTOPAY_MANAGE_BUTTON", "Автоплатеж"), MANAGE_CALLBACK),
            ),
        )
        return True

    # Деньги списаны, а продлить не вышло (тариф сменился, подписка не та):
    # деньги на балансе, автоплатеж снимаем, чтобы не списывать дальше.
    logger.error(
        "Автоплатеж на продлении: списание %s пользователя %s не продлило тариф",
        payment.id,
        user.telegram_id,
    )
    await log_event(
        fresh_user,
        ACTION_RENEW_FAILED,
        subscription=subscription,
        amount_kopeks=payment.amount_kopeks,
        details=details,
    )
    try:
        await _payment_service(bot).cancel_platega_subscription(
            db, subscription_id=subscription.id, user_id=subscription.user_id
        )
    except Exception as error:  # pragma: no cover
        logger.error("Автоплатеж на продлении: не отключён после сбоя продления: %s", error)
    await _send(
        bot,
        fresh_user,
        texts.t(
            "RENEWAL_AUTOPAY_RENEW_FAILED",
            "Списали {amount} по автоплатежу, но продлить подписку не получилось — "
            "деньги на балансе. Автоплатеж отключили.\n\n"
            "Продлить можно с баланса, если что-то не так — напиши в поддержку.",
        ).format(amount=_rub(payment.amount_kopeks)),
        _keyboard(
            texts,
            (texts.t("RENEWAL_AUTOPAY_RENEW_BUTTON", "Продлить подписку"), RENEW_CALLBACK),
            (texts.t("SUPPORT_BUTTON", "🆘 Поддержка"), "menu_support"),
        ),
    )
    return True


async def handle_failed_charge(db: AsyncSession, subscription: PlategaSubscription, *, bot=None) -> None:
    """Списание отклонено (CANCELED). Подписка Platega после этого мертва."""
    if getattr(subscription, "purpose", None) != PURPOSE:
        return
    user = await db.get(User, subscription.user_id)
    if user is None:
        return
    if await _paid_charges(db, subscription.id) == 0:
        # Первый платёж-привязка не прошёл: человек ещё на экране оплаты.
        await log_event(user, ACTION_CONNECT_FAILED, subscription=subscription)
        return
    await log_event(user, ACTION_CHARGE_FAILED, subscription=subscription)
    from app.localization.texts import get_texts

    texts = get_texts(getattr(user, "language", None) or settings.DEFAULT_LANGUAGE)
    await _send(
        bot,
        user,
        texts.t(
            "RENEWAL_AUTOPAY_CHARGE_FAILED",
            "Не получилось списать {amount} по автоплатежу, автоплатеж отключён.\n\n"
            "Продлить подписку можно разово по обычной цене.",
        ).format(amount=_rub(subscription.amount_kopeks)),
        _keyboard(
            texts,
            (texts.t("RENEWAL_AUTOPAY_RENEW_BUTTON", "Продлить подписку"), RENEW_CALLBACK),
        ),
    )


async def handle_status_change(subscription: PlategaSubscription, status: str) -> None:
    if getattr(subscription, "purpose", None) != PURPOSE:
        return
    if status == "SUBSCRIPTION_CANCELLED":
        await log_event(subscription.user_id, ACTION_CANCELLED, subscription=subscription,
                        details={"by": "provider"})
    elif status == "SUBSCRIPTION_FAILED":
        await log_event(subscription.user_id, ACTION_LINK_EXPIRED, subscription=subscription)


# ---------------------------------------------------------------- смена состава


async def check_composition(
    user_id: int,
    *,
    plan_id: Optional[int] = None,
    period_days: Optional[int] = None,
    check_ip: bool = False,
    bot=None,
) -> None:
    """Тариф, срок или IP разошлись с автоплатежом — отключаем и пишем человеку.

    Своя сессия: вызывается после коммита покупки, сбой не ломает покупку.
    """
    try:
        async with _session_factory() as db:
            subscription = await get_active_autopay(db, user_id)
            if subscription is None:
                return
            reason = None
            if plan_id is not None and subscription.plan_id != int(plan_id):
                reason = "plan"
            elif period_days is not None and subscription.period_days != int(period_days):
                reason = "period"
            elif check_ip and bool(subscription.dedicated_ip_kopeks) != await _ip_renews(db, user_id):
                reason = "ip"
            if reason is None:
                return
            await _disable(db, subscription, reason=reason, plan_id=plan_id, period_days=period_days, bot=bot)
    except Exception as error:
        logger.error(
            "Автоплатеж на продлении: ошибка проверки состава пользователя %s: %s",
            user_id,
            error,
            exc_info=True,
        )


async def _disable(
    db: AsyncSession,
    subscription: PlategaSubscription,
    *,
    reason: str,
    plan_id: Optional[int],
    period_days: Optional[int],
    bot=None,
) -> None:
    from app.localization.texts import get_texts

    user = await db.get(User, subscription.user_id)
    result = await _payment_service(bot).cancel_platega_subscription(
        db, subscription_id=subscription.id, user_id=subscription.user_id
    )
    if not result:
        logger.error(
            "Автоплатеж на продлении: Platega не отключила подписку %s (%s) — списания продолжатся",
            subscription.id,
            reason,
        )
        await log_event(subscription.user_id, ACTION_DISABLED, subscription=subscription,
                        details={"reason": reason, "cancel_failed": True})
        return
    logger.info(
        "Автоплатеж на продлении %s пользователя %s отключён: %s",
        subscription.id,
        subscription.user_id,
        reason,
    )
    await log_event(subscription.user_id, ACTION_DISABLED, subscription=subscription,
                    details={"reason": reason})
    if user is None:
        return
    texts = get_texts(getattr(user, "language", None) or settings.DEFAULT_LANGUAGE)
    reasons = {
        "plan": texts.t("RENEWAL_AUTOPAY_REASON_PLAN", "ты сменил тариф"),
        "period": texts.t("RENEWAL_AUTOPAY_REASON_PERIOD", "ты продлил подписку на другой срок"),
        "ip": texts.t("RENEWAL_AUTOPAY_REASON_IP", "изменился выделенный IP"),
    }
    reconnect = RENEW_CALLBACK
    if (
        reason != "ip"
        and plan_id
        and period_days in PERIODS
        and get_variant(user) == VARIANT_AUTOPAY
    ):
        reconnect = f"tariff_renew:{int(plan_id)}:{int(period_days)}"
    await _send(
        bot,
        user,
        texts.t(
            "RENEWAL_AUTOPAY_DISABLED",
            "Автоплатеж на {amount} отключён: {reason}. По старой сумме больше "
            "ничего не спишем.\n\n"
            "Подключить автоплатеж заново на новых условиях: «Продлить» → срок → «Автоплатеж».",
        ).format(amount=_rub(subscription.amount_kopeks), reason=reasons[reason]),
        _keyboard(
            texts,
            (texts.t("RENEWAL_AUTOPAY_RECONNECT_BUTTON", "Подключить заново"), reconnect),
        ),
    )


def schedule_composition_check(user_id: int, **kwargs) -> None:
    """То же, что check_composition, но не задерживает ответ пользователю."""
    if not user_id or _default_bot is None:
        # Сервис не запущен (тесты, скрипты): фоновую проверку не заводим.
        return
    try:
        asyncio.get_running_loop().create_task(check_composition(user_id, **kwargs))
    except RuntimeError:  # pragma: no cover - нет цикла (скрипты)
        pass


# ---------------------------------------------------------------- напоминания


async def send_due_reminders(bot=None, now: Optional[datetime] = None) -> int:
    from app.localization.texts import get_texts
    from app.services.plan_pricing_service import get_plan_by_id

    now = now or datetime.utcnow()
    sent = 0
    async with _session_factory() as db:
        rows = (
            await db.execute(
                select(PlategaSubscription).where(
                    PlategaSubscription.purpose == PURPOSE,
                    PlategaSubscription.status == STATUS_ACTIVE,
                    PlategaSubscription.next_charge_at.is_not(None),
                    PlategaSubscription.next_charge_at > now,
                    PlategaSubscription.next_charge_at <= now + REMINDER_FAR,
                )
            )
        ).scalars().all()
        for subscription in rows:
            next_at = subscription.next_charge_at
            if now >= next_at - REMINDER_NEAR:
                if subscription.reminder_near_for == next_at:
                    continue
                kind = "near"
            elif subscription.period_days == 90:
                if subscription.reminder_far_for == next_at:
                    continue
                kind = "far"
            else:
                continue

            user = await db.get(User, subscription.user_id)
            if user is None:
                continue
            texts = get_texts(getattr(user, "language", None) or settings.DEFAULT_LANGUAGE)
            plan = await get_plan_by_id(db, subscription.plan_id) if subscription.plan_id else None
            fmt = {
                "amount": _rub(subscription.amount_kopeks),
                "plan": getattr(plan, "display_name", None) or getattr(plan, "code", "") or "",
                "period": period_phrase(texts, subscription.period_days or 30),
                "date": _fmt_date(next_at, "%d.%m"),
            }
            if kind == "near":
                text = texts.t(
                    "RENEWAL_AUTOPAY_REMINDER_NEAR",
                    "Завтра, {date}, спишем {amount} по СБП за продление {plan} на {period}.\n\n"
                    "Отключить: Управление подпиской → Автоплатеж.",
                ).format(**fmt)
                subscription.reminder_near_for = next_at
            else:
                text = texts.t(
                    "RENEWAL_AUTOPAY_REMINDER_FAR",
                    "Через 3 дня, {date}, спишем {amount} по СБП за продление {plan} на {period}.\n\n"
                    "Отключить: Управление подпиской → Автоплатеж.",
                ).format(**fmt)
                subscription.reminder_far_for = next_at
            # Отмечаем до отправки: лучше пропустить напоминание, чем прислать два.
            await db.commit()
            delivered = await _send(
                bot,
                user,
                text,
                _keyboard(
                    texts,
                    (texts.t("RENEWAL_AUTOPAY_MANAGE_BUTTON", "Автоплатеж"), MANAGE_CALLBACK),
                ),
            )
            await log_event(
                user,
                ACTION_REMINDER,
                subscription=subscription,
                details={"kind": kind, "next_charge_at": next_at.isoformat(), "delivered": delivered},
            )
            sent += 1
    return sent


async def _reminder_loop() -> None:
    while True:
        try:
            sent = await send_due_reminders()
            if sent:
                logger.info("🔔 Автоплатеж на продлении: отправлено напоминаний %s", sent)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            logger.error("Автоплатеж на продлении: ошибка цикла напоминаний: %s", error, exc_info=True)
        await asyncio.sleep(REMINDER_LOOP_SECONDS)


def start(bot) -> None:
    """Запоминает бот для фоновых сообщений и запускает цикл напоминаний."""
    global _default_bot, _reminder_task
    _default_bot = bot
    if _reminder_task is None or _reminder_task.done():
        _reminder_task = asyncio.get_running_loop().create_task(_reminder_loop())


def stop() -> None:
    global _reminder_task
    if _reminder_task is not None and not _reminder_task.done():
        _reminder_task.cancel()
    _reminder_task = None
