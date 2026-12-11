"""Automatic subscription purchase from a saved cart after balance top-up."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

from aiogram import Bot
from aiogram.types import FSInputFile, InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.crud.subscription import extend_subscription
from app.database.crud.subscription_event import (
    record_subscription_purchase_event,
    record_subscription_renewal_event,
)
from app.database.crud.transaction import create_transaction
from app.database.crud.user import subtract_user_balance
from app.database.models import Subscription, TransactionType, User
from app.localization.texts import get_texts
from app.services.admin_notification_service import AdminNotificationService
from app.services.cold_solo_offer_service import cold_solo_offer_service
from app.services.hot_invoice_offer_service import hot_invoice_offer_service
from app.services.expired_subscription_offer_service import expired_subscription_offer_service
from app.services.legacy_pro_offer_service import legacy_pro_offer_service
from app.services import year_upsell_service
from app.services import renewal_autopay_service
from app.services.subscription_checkout_service import clear_subscription_checkout_draft
from app.services.subscription_purchase_service import (
    PurchaseOptionsContext,
    PurchasePricingResult,
    PurchaseSelection,
    PurchaseValidationError,
    PurchaseBalanceError,
    MiniAppSubscriptionPurchaseService,
)
from app.services.subscription_service import SubscriptionService
from app.services.user_cart_service import user_cart_service
from app.branding.context import use_brand_for_user
from app.utils.bot_registry import bot_for_user, get_logo_for_bot
from app.utils.pricing_utils import format_period_description
from app.utils.success_notifications import (
    build_success_management_keyboard,
    format_subscription_purchase_success,
    format_subscription_renewal_success,
    subscription_plan_name,
)
from app.utils.timezone import format_local_datetime

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class AutoPurchaseContext:
    """Aggregated data prepared for automatic checkout processing."""

    context: PurchaseOptionsContext
    pricing: PurchasePricingResult
    selection: PurchaseSelection
    service: MiniAppSubscriptionPurchaseService


@dataclass(slots=True)
class AutoExtendContext:
    """Data required to automatically extend an existing subscription."""

    subscription: Subscription
    period_days: int
    price_kopeks: int
    description: str
    device_limit: Optional[int] = None
    traffic_limit_gb: Optional[int] = None
    squad_uuid: Optional[str] = None
    consume_promo_offer: bool = False


async def _prepare_auto_purchase(
    db: AsyncSession,
    user: User,
    cart_data: dict,
) -> Optional[AutoPurchaseContext]:
    """Builds purchase context and pricing for a saved cart."""

    period_days = int(cart_data.get("period_days") or 0)
    if period_days <= 0:
        logger.info(
            "🔁 Автопокупка: у пользователя %s нет корректного периода в сохранённой корзине",
            user.telegram_id,
        )
        return None

    miniapp_service = MiniAppSubscriptionPurchaseService()
    context = await miniapp_service.build_options(db, user)

    period_config = context.period_map.get(f"days:{period_days}")
    if not period_config:
        logger.warning(
            "🔁 Автопокупка: период %s дней недоступен для пользователя %s",
            period_days,
            user.telegram_id,
        )
        return None

    traffic_value = cart_data.get("traffic_gb")
    if traffic_value is None:
        traffic_value = (
            period_config.traffic.current_value
            if period_config.traffic.current_value is not None
            else period_config.traffic.default_value or 0
        )
    else:
        traffic_value = int(traffic_value)

    devices = int(cart_data.get("devices") or period_config.devices.current or 1)
    servers = list(cart_data.get("countries") or [])
    if not servers:
        servers = list(period_config.servers.default_selection)

    selection = PurchaseSelection(
        period=period_config,
        traffic_value=traffic_value,
        servers=servers,
        devices=devices,
    )

    pricing = await miniapp_service.calculate_pricing(db, context, selection)
    return AutoPurchaseContext(
        context=context,
        pricing=pricing,
        selection=selection,
        service=miniapp_service,
    )


def _safe_int(value: Optional[object], default: int = 0) -> int:
    try:
        return int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


async def _prepare_auto_extend_context(
    db: AsyncSession,
    user: User,
    cart_data: dict,
) -> Optional[AutoExtendContext]:
    subscription = getattr(user, "subscription", None)
    if subscription is None:
        from app.database.crud.subscription import get_subscription_by_user_id

        subscription = await get_subscription_by_user_id(db, user.id)
    if subscription is None:
        logger.info(
            "🔁 Автопокупка: у пользователя %s нет активной подписки для продления",
            user.telegram_id,
        )
        return None

    saved_subscription_id = cart_data.get("subscription_id")
    if saved_subscription_id is not None:
        saved_subscription_id = _safe_int(saved_subscription_id, subscription.id)
        if saved_subscription_id != subscription.id:
            logger.warning(
                "🔁 Автопокупка: сохранённая подписка %s не совпадает с текущей %s у пользователя %s",
                saved_subscription_id,
                subscription.id,
                user.telegram_id,
            )
            return None

    period_days = _safe_int(cart_data.get("period_days"))
    price_kopeks = _safe_int(
        cart_data.get("total_price")
        or cart_data.get("price")
        or cart_data.get("final_price"),
    )

    if period_days <= 0:
        logger.warning(
            "🔁 Автопокупка: некорректное количество дней продления (%s) у пользователя %s",
            period_days,
            user.telegram_id,
        )
        return None

    if price_kopeks <= 0:
        logger.warning(
            "🔁 Автопокупка: некорректная цена продления (%s) у пользователя %s",
            price_kopeks,
            user.telegram_id,
        )
        return None

    description = cart_data.get("description") or f"Продление подписки на {period_days} дней"

    device_limit = cart_data.get("device_limit")
    if device_limit is not None:
        device_limit = _safe_int(device_limit, subscription.device_limit)

    traffic_limit_gb = cart_data.get("traffic_limit_gb")
    if traffic_limit_gb is not None:
        traffic_limit_gb = _safe_int(traffic_limit_gb, subscription.traffic_limit_gb or 0)

    squad_uuid = cart_data.get("squad_uuid")
    consume_promo_offer = bool(cart_data.get("consume_promo_offer"))

    return AutoExtendContext(
        subscription=subscription,
        period_days=period_days,
        price_kopeks=price_kopeks,
        description=description,
        device_limit=device_limit,
        traffic_limit_gb=traffic_limit_gb,
        squad_uuid=squad_uuid,
        consume_promo_offer=consume_promo_offer,
    )


def _apply_extension_updates(context: AutoExtendContext) -> None:
    """
    Применяет обновления лимитов подписки (трафик, устройства, серверы).
    НЕ изменяет is_trial - это делается позже после успешного коммита продления.
    """
    subscription = context.subscription

    # Обновляем лимиты для триальной подписки
    if subscription.is_trial:
        # НЕ удаляем триал здесь! Это будет сделано после успешного extend_subscription()
        # subscription.is_trial = False  # УДАЛЕНО: преждевременное удаление триала
        # При покупке платной подписки трафик всегда безлимитный
        subscription.traffic_limit_gb = 0
        if context.device_limit is not None:
            subscription.device_limit = max(subscription.device_limit, context.device_limit)
        if context.squad_uuid and context.squad_uuid not in (subscription.connected_squads or []):
            subscription.connected_squads = (subscription.connected_squads or []) + [context.squad_uuid]
    else:
        # Обновляем лимиты для платной подписки
        if context.traffic_limit_gb not in (None, 0):
            subscription.traffic_limit_gb = context.traffic_limit_gb
        if (
            context.device_limit is not None
            and context.device_limit > subscription.device_limit
        ):
            subscription.device_limit = context.device_limit
        if context.squad_uuid and context.squad_uuid not in (subscription.connected_squads or []):
            subscription.connected_squads = (subscription.connected_squads or []) + [context.squad_uuid]


async def _auto_extend_subscription(
    db: AsyncSession,
    user: User,
    cart_data: dict,
    *,
    bot: Optional[Bot] = None,
) -> bool:
    bot = bot_for_user(user, bot)
    try:
        prepared = await _prepare_auto_extend_context(db, user, cart_data)
    except Exception as error:  # pragma: no cover - defensive logging
        logger.error(
            "❌ Автопокупка: ошибка подготовки данных продления для пользователя %s: %s",
            user.telegram_id,
            error,
            exc_info=True,
        )
        return False

    if prepared is None:
        return False

    if user.balance_kopeks < prepared.price_kopeks:
        logger.info(
            "🔁 Автопокупка: у пользователя %s недостаточно средств для продления (%s < %s)",
            user.telegram_id,
            user.balance_kopeks,
            prepared.price_kopeks,
        )
        return False

    try:
        deducted = await subtract_user_balance(
            db,
            user,
            prepared.price_kopeks,
            prepared.description,
            consume_promo_offer=prepared.consume_promo_offer,
        )
    except Exception as error:  # pragma: no cover - defensive logging
        logger.error(
            "❌ Автопокупка: ошибка списания средств при продлении пользователя %s: %s",
            user.telegram_id,
            error,
            exc_info=True,
        )
        return False

    if not deducted:
        logger.warning(
            "❌ Автопокупка: списание средств для продления подписки пользователя %s не выполнено",
            user.telegram_id,
        )
        return False

    subscription = prepared.subscription
    old_end_date = subscription.end_date
    was_trial = subscription.is_trial  # Запоминаем, была ли подписка триальной

    _apply_extension_updates(prepared)

    try:
        updated_subscription = await extend_subscription(
            db,
            subscription,
            prepared.period_days,
        )

        # НОВОЕ: Конвертируем триал в платную подписку ТОЛЬКО после успешного продления
        if was_trial and subscription.is_trial:
            subscription.is_trial = False
            subscription.status = "active"
            subscription.traffic_limit_gb = 0  # безлимитный трафик при конверсии триала
            user.has_had_paid_subscription = True
            await db.commit()
            logger.info(
                "✅ Триал конвертирован в платную подписку %s для пользователя %s",
                subscription.id,
                user.telegram_id,
            )

    except Exception as error:  # pragma: no cover - defensive logging
        logger.error(
            "❌ Автопокупка: не удалось продлить подписку пользователя %s: %s",
            user.telegram_id,
            error,
            exc_info=True,
        )
        # НОВОЕ: Откатываем изменения при ошибке
        await db.rollback()
        return False

    transaction = None
    try:
        transaction = await create_transaction(
            db=db,
            user_id=user.id,
            type=TransactionType.SUBSCRIPTION_PAYMENT,
            amount_kopeks=prepared.price_kopeks,
            description=prepared.description,
        )
    except Exception as error:  # pragma: no cover - defensive logging
        logger.error(
            "⚠️ Автопокупка: не удалось зафиксировать транзакцию продления для пользователя %s: %s",
            user.telegram_id,
            error,
            exc_info=True,
        )

    await record_subscription_renewal_event(
        db,
        user_id=user.id,
        subscription_id=updated_subscription.id,
        transaction_id=getattr(transaction, "id", None),
        amount_kopeks=prepared.price_kopeks,
        occurred_at=(transaction.completed_at or transaction.created_at) if transaction else None,
        period_days=prepared.period_days,
        previous_end_date=old_end_date,
        new_end_date=updated_subscription.end_date,
        payment_method=getattr(transaction, "payment_method", None),
        balance_after=user.balance_kopeks,
        source="auto_extend",
    )

    subscription_service = SubscriptionService()
    try:
        await subscription_service.update_remnawave_user(
            db,
            updated_subscription,
            reset_traffic=settings.RESET_TRAFFIC_ON_PAYMENT,
            reset_reason="продление подписки",
        )
    except Exception as error:  # pragma: no cover - defensive logging
        logger.error(
            "⚠️ Автопокупка: не удалось обновить RemnaWave пользователя %s после продления: %s",
            user.telegram_id,
            error,
        )

    await user_cart_service.delete_user_cart(user.id)
    await clear_subscription_checkout_draft(user.id)

    with use_brand_for_user(user):
        texts = get_texts(getattr(user, "language", "ru"))
        period_label = format_period_description(
            prepared.period_days,
            getattr(user, "language", "ru"),
        )
        new_end_date = updated_subscription.end_date
        end_date_label = format_local_datetime(new_end_date, "%d.%m.%Y %H:%M")

        if bot:
            try:
                notification_service = AdminNotificationService(bot)
                await notification_service.send_subscription_extension_notification(
                    db,
                    user,
                    updated_subscription,
                    transaction,
                    prepared.period_days,
                    old_end_date,
                    new_end_date=new_end_date,
                    balance_after=user.balance_kopeks,
                    record_event=False,
                )
            except Exception as error:  # pragma: no cover - defensive logging
                logger.error(
                    "⚠️ Автопокупка: не удалось уведомить администраторов о продлении пользователя %s: %s",
                    user.telegram_id,
                    error,
                )

            try:
                full_message = format_subscription_renewal_success(
                    plan=subscription_plan_name(updated_subscription),
                    days=prepared.period_days,
                    end_date=new_end_date,
                )

                keyboard = build_success_management_keyboard()

                await bot.send_message(
                    chat_id=user.telegram_id,
                    text=full_message,
                    reply_markup=keyboard,
                    parse_mode="HTML",
                )
            except Exception as error:  # pragma: no cover - defensive logging
                logger.error(
                    "⚠️ Автопокупка: не удалось уведомить пользователя %s о продлении: %s",
                    user.telegram_id,
                    error,
                )

    logger.info(
        "✅ Автопокупка: подписка продлена на %s дней для пользователя %s",
        prepared.period_days,
        user.telegram_id,
    )

    return True


async def _auto_add_devices(
    db: AsyncSession,
    user: User,
    cart_data: dict,
    *,
    bot: Optional[Bot] = None,
) -> bool:
    """Автоматическое добавление устройств после пополнения баланса."""
    from app.database.crud.subscription import get_subscription_by_user_id

    bot = bot_for_user(user, bot)

    device_count = _safe_int(cart_data.get("device_count"))
    current_devices = _safe_int(cart_data.get("current_devices"))
    price_kopeks = _safe_int(cart_data.get("total_price"))
    saved_subscription_id = cart_data.get("subscription_id")

    if device_count <= 0 or price_kopeks <= 0:
        logger.warning(
            "🔁 Автопокупка устройств: некорректные параметры (devices=%s, price=%s) у пользователя %s",
            device_count, price_kopeks, user.telegram_id,
        )
        return False

    subscription = await get_subscription_by_user_id(db, user.id)
    if subscription is None:
        logger.info(
            "🔁 Автопокупка устройств: у пользователя %s нет активной подписки",
            user.telegram_id,
        )
        return False

    if saved_subscription_id is not None:
        if _safe_int(saved_subscription_id, subscription.id) != subscription.id:
            logger.warning(
                "🔁 Автопокупка устройств: подписка %s не совпадает с текущей %s у пользователя %s",
                saved_subscription_id, subscription.id, user.telegram_id,
            )
            return False

    if user.balance_kopeks < price_kopeks:
        logger.info(
            "🔁 Автопокупка устройств: у пользователя %s недостаточно средств (%s < %s)",
            user.telegram_id, user.balance_kopeks, price_kopeks,
        )
        return False

    try:
        deducted = await subtract_user_balance(
            db, user, price_kopeks,
            f"Изменение количества устройств с {current_devices} до {device_count}",
        )
    except Exception as error:
        logger.error(
            "❌ Автопокупка устройств: ошибка списания средств у пользователя %s: %s",
            user.telegram_id, error, exc_info=True,
        )
        return False

    if not deducted:
        return False

    old_device_limit = subscription.device_limit
    subscription.device_limit = device_count

    try:
        from datetime import datetime
        subscription.updated_at = datetime.utcnow()
        await db.commit()
    except Exception as error:
        logger.error(
            "❌ Автопокупка устройств: ошибка коммита для пользователя %s: %s",
            user.telegram_id, error, exc_info=True,
        )
        await db.rollback()
        return False

    try:
        await create_transaction(
            db=db,
            user_id=user.id,
            type=TransactionType.SUBSCRIPTION_PAYMENT,
            amount_kopeks=price_kopeks,
            description=f"Изменение устройств с {current_devices} до {device_count} (автопокупка)",
        )
    except Exception as error:
        logger.error(
            "⚠️ Автопокупка устройств: не удалось создать транзакцию для пользователя %s: %s",
            user.telegram_id, error, exc_info=True,
        )

    subscription_service = SubscriptionService()
    try:
        await subscription_service.update_remnawave_user(db, subscription)
    except Exception as error:
        logger.error(
            "⚠️ Автопокупка устройств: ошибка обновления RemnaWave для пользователя %s: %s",
            user.telegram_id, error,
        )

    await user_cart_service.delete_user_cart(user.id)

    with use_brand_for_user(user):
        texts = get_texts(getattr(user, "language", "ru"))

        if bot:
            try:
                notification_service = AdminNotificationService(bot)
                await notification_service.send_subscription_update_notification(
                    db, user, subscription, "devices", old_device_limit, device_count, price_kopeks
                )
            except Exception as error:
                logger.error(
                    "⚠️ Автопокупка устройств: ошибка уведомления админов для пользователя %s: %s",
                    user.telegram_id, error,
                )

            try:
                success_text = (
                    "✅ Количество устройств увеличено!\n\n"
                    f"📱 Было: {old_device_limit} → Стало: {device_count}\n"
                    f"💰 Списано: {texts.format_price(price_kopeks)}"
                )
                keyboard = InlineKeyboardMarkup(
                    inline_keyboard=[
                        [InlineKeyboardButton(
                            text=texts.t("MY_SUBSCRIPTION_BUTTON", "📱 My subscription"),
                            callback_data="subscription",
                        )],
                        [InlineKeyboardButton(
                            text=texts.t("BACK_TO_MAIN_MENU_BUTTON", "🏠 Main menu"),
                            callback_data="back_to_menu",
                        )],
                    ]
                )
                logo_path = get_logo_for_bot(bot.id if bot else None)
                if settings.ENABLE_LOGO_MODE and logo_path.exists():
                    await bot.send_photo(
                        chat_id=user.telegram_id,
                        photo=FSInputFile(logo_path),
                        caption=success_text,
                        reply_markup=keyboard,
                        parse_mode="HTML",
                    )
                else:
                    await bot.send_message(
                        chat_id=user.telegram_id,
                        text=success_text,
                        reply_markup=keyboard,
                        parse_mode="HTML",
                    )
            except Exception as error:
                logger.error(
                    "⚠️ Автопокупка устройств: ошибка уведомления пользователя %s: %s",
                    user.telegram_id, error,
                )

    logger.info(
        "✅ Автопокупка устройств: %s → %s для пользователя %s",
        old_device_limit, device_count, user.telegram_id,
    )
    return True


def _cyber_monday_note(transaction, subscription) -> str:
    from app.services import cyber_monday_service

    if transaction is None or not cyber_monday_service.is_gift_transaction(transaction):
        return ""
    return cyber_monday_service.success_note(subscription.end_date)


async def _notify_auto_tariff_success(
    bot: Bot, user: User, period_label: str, extra_note: str = ""
) -> None:
    """Send the user the same kind of success card the legacy auto-purchase sends.

    `extra_note` — строка после основного текста (подарок Кибер-понедельника).
    """
    bot = bot_for_user(user, bot)
    with use_brand_for_user(user):
        texts = get_texts(getattr(user, "language", "ru"))
        try:
            auto_message = texts.t(
                "AUTO_PURCHASE_SUBSCRIPTION_SUCCESS",
                "✅ Subscription purchased automatically after balance top-up ({period}).",
            ).format(period=period_label)
            hint_message = texts.t(
                "AUTO_PURCHASE_SUBSCRIPTION_HINT",
                "Open the ‘My subscription’ section to access your link.",
            )
            full_message = "\n\n".join(
                part.strip()
                for part in [auto_message, extra_note, hint_message]
                if part and part.strip()
            )

            keyboard = InlineKeyboardMarkup(
                inline_keyboard=[
                    [
                        InlineKeyboardButton(
                            text=texts.t("MY_SUBSCRIPTION_BUTTON", "📱 My subscription"),
                            callback_data="subscription",
                        )
                    ],
                    [
                        InlineKeyboardButton(
                            text=texts.t("BACK_TO_MAIN_MENU_BUTTON", "🏠 Main menu"),
                            callback_data="back_to_menu",
                        )
                    ],
                ]
            )

            logo_path = get_logo_for_bot(bot.id if bot else None)
            if settings.ENABLE_LOGO_MODE and logo_path.exists():
                await bot.send_photo(
                    chat_id=user.telegram_id,
                    photo=FSInputFile(logo_path),
                    caption=full_message,
                    reply_markup=keyboard,
                    parse_mode="HTML",
                )
            else:
                await bot.send_message(
                    chat_id=user.telegram_id,
                    text=full_message,
                    reply_markup=keyboard,
                    parse_mode="HTML",
                )
        except Exception as error:  # pragma: no cover - defensive logging
            logger.error(
                "⚠️ Автопокупка тарифа: не удалось уведомить пользователя %s: %s",
                user.telegram_id,
                error,
            )


async def _auto_tariff_purchase(
    db: AsyncSession,
    user: User,
    cart_data: dict,
    *,
    bot: Optional[Bot] = None,
) -> bool:
    """Finalize a tiered-plan (App/Solo/Plus/Pro) purchase/renewal/upgrade from a saved intent
    cart after a balance top-up. Mirrors the legacy à-la-carte auto-purchase."""
    from app.database.crud.user import get_user_by_id
    from app.handlers.subscription.tariffs import (
        _resolve_active_subscription,
        _resolve_renewable_subscription,
        finalize_tariff_purchase,
        finalize_tariff_renewal,
        finalize_tier_switch,
    )
    from app.services.plan_pricing_service import (
        calculate_upgrade_delta,
        get_current_plan_price_for_period,
        get_plan_by_id,
        get_plan_price,
        resolve_pricing_cohort,
    )

    tariff_op = (cart_data.get("tariff_op") or "purchase").lower()
    plan_id = _safe_int(cart_data.get("plan_id"))
    period_days = _safe_int(cart_data.get("period_days"))
    if plan_id <= 0 or period_days <= 0:
        logger.warning(
            "🔁 Автопокупка тарифа: некорректные plan_id/period в корзине пользователя %s",
            user.telegram_id,
        )
        return False

    # Re-fetch the user so the subscription relationship is eagerly loaded —
    # the finalize_* helpers read user.subscription directly.
    fresh_user = await get_user_by_id(db, user.id)
    if fresh_user is None:
        return False
    user = fresh_user
    # Charge the same cohort price the user saw when the cart was saved: the
    # cart remembers it (a price scheme depends on the bot they bought in).
    cohort = cart_data.get("pricing_cohort") or resolve_pricing_cohort(user)

    plan = await get_plan_by_id(db, plan_id)
    if not plan or not plan.is_active:
        logger.warning("🔁 Автопокупка тарифа: план %s недоступен", plan_id)
        return False

    fixed_offer = None
    fixed_offer_price = None
    offer_type = cart_data.get("offer_type")
    if offer_type == cold_solo_offer_service.NOTIFICATION_TYPE:
        if tariff_op != "purchase":
            logger.warning("🔁 Автопокупка тарифа: cold Solo offer поддерживает только purchase")
            return False
        fixed_offer_price, fixed_offer = await cold_solo_offer_service.get_price_override(
            db,
            user.id,
            plan_code=plan.code,
            period_days=period_days,
        )
        expected_offer_id = _safe_int(cart_data.get("offer_id"))
        expected_price = _safe_int(cart_data.get("price_override_kopeks"))
        if (
            fixed_offer is None
            or fixed_offer_price is None
            or (expected_offer_id and fixed_offer.id != expected_offer_id)
            or expected_price != fixed_offer_price
        ):
            logger.info(
                "🔁 Автопокупка тарифа: cold Solo offer недействителен для пользователя %s",
                user.telegram_id,
            )
            return False

    elif offer_type in legacy_pro_offer_service.NOTIFICATION_TYPES:
        if tariff_op != "purchase":
            logger.warning("🔁 Автопокупка тарифа: Legacy Pro offer поддерживает только purchase")
            return False
        fixed_offer_price, fixed_offer = await legacy_pro_offer_service.get_price_override(
            db,
            user.id,
            plan_code=plan.code,
            period_days=period_days,
        )
        expected_offer_id = _safe_int(cart_data.get("offer_id"))
        expected_price = _safe_int(cart_data.get("price_override_kopeks"))
        if (
            fixed_offer is None
            or fixed_offer_price is None
            or (expected_offer_id and fixed_offer.id != expected_offer_id)
            or expected_price != fixed_offer_price
        ):
            logger.info(
                "🔁 Автопокупка тарифа: Legacy Pro offer недействителен для пользователя %s",
                user.telegram_id,
            )
            return False

    elif offer_type == hot_invoice_offer_service.NOTIFICATION_TYPE:
        base_offer_price = await get_plan_price(
            db,
            plan.id,
            period_days,
            cohort=cohort,
        )
        fixed_offer_price, fixed_offer = await hot_invoice_offer_service.get_price_override(
            db,
            user.id,
            plan_code=plan.code,
            period_days=period_days,
            base_price_kopeks=base_offer_price,
            validate_campaign=False,
        )
        expected_offer_id = _safe_int(cart_data.get("offer_id"))
        expected_price = _safe_int(cart_data.get("price_override_kopeks"))
        if (
            expected_offer_id <= 0
            or fixed_offer is None
            or fixed_offer_price is None
            or not hot_invoice_offer_service.is_offer_activated(fixed_offer)
            or fixed_offer.id != expected_offer_id
            or expected_price != fixed_offer_price
        ):
            logger.info(
                "🔁 Автопокупка тарифа: Segment B offer недействителен для пользователя %s",
                user.telegram_id,
            )
            return False

    elif offer_type == year_upsell_service.OFFER_TYPE:
        # Год с экрана «год вместо месяца»: цена — та, что была на экране.
        expected_price = _safe_int(cart_data.get("price_override_kopeks"))
        fixed_offer_price = year_upsell_service.year_offer_price(user, plan.code)
        if (
            tariff_op != "purchase"
            or period_days != year_upsell_service.YEAR_PERIOD_DAYS
            or fixed_offer_price is None
            or expected_price != fixed_offer_price
        ):
            logger.info(
                "🔁 Автопокупка тарифа: цена года с экрана недействительна для пользователя %s",
                user.telegram_id,
            )
            return False

    elif offer_type == renewal_autopay_service.OFFER_TYPE:
        # Списание автоплатежа Platega на продлении: цена закреплена в подписке.
        fixed_offer_price = await renewal_autopay_service.locked_price(db, cart_data)
        expected_price = _safe_int(cart_data.get("price_override_kopeks"))
        if (
            tariff_op != "renew"
            or fixed_offer_price is None
            or expected_price != fixed_offer_price
        ):
            logger.info(
                "🔁 Автопокупка тарифа: цена автоплатежа на продлении недействительна для %s",
                user.telegram_id,
            )
            return False

    elif offer_type == expired_subscription_offer_service.NOTIFICATION_TYPE:
        base_offer_price = await get_plan_price(
            db,
            plan.id,
            period_days,
            cohort=cohort,
        )
        fixed_offer_price, fixed_offer = await expired_subscription_offer_service.get_price_override(
            db,
            user.id,
            plan_code=plan.code,
            period_days=period_days,
            base_price_kopeks=base_offer_price,
            validate_campaign=False,
        )
        expected_offer_id = _safe_int(cart_data.get("offer_id"))
        expected_price = _safe_int(cart_data.get("price_override_kopeks"))
        if (
            expected_offer_id <= 0
            or fixed_offer is None
            or fixed_offer_price is None
            or not expired_subscription_offer_service.is_offer_activated(fixed_offer)
            or fixed_offer.id != expected_offer_id
            or expected_price != fixed_offer_price
        ):
            logger.info(
                "🔁 Автопокупка тарифа: Segment C offer недействителен для пользователя %s",
                user.telegram_id,
            )
            return False

    subscription = None
    transaction = None
    old_end_date = None
    was_trial_conversion = False
    try:
        if tariff_op == "upgrade":
            active_sub = await _resolve_active_subscription(user)
            if not active_sub:
                logger.info(
                    "🔁 Автопокупка тарифа: нет активной подписки для апгрейда %s",
                    user.telegram_id,
                )
                return False
            switch_period = active_sub.plan_period_days or period_days
            new_price = await get_plan_price(db, plan.id, switch_period, cohort=cohort)
            current_price = await get_current_plan_price_for_period(db, active_sub, user)
            if new_price is None:
                return False
            base_new_price = new_price
            if fixed_offer_price is not None:
                new_price = fixed_offer_price
            delta = calculate_upgrade_delta(active_sub, plan, new_price, current_price)
            if delta > 0 and user.balance_kopeks < delta:
                logger.info(
                    "🔁 Автопокупка тарифа: недостаточно средств для апгрейда %s (%s < %s)",
                    user.telegram_id, user.balance_kopeks, delta,
                )
                return False
            subscription = await finalize_tier_switch(db, user, active_sub, plan, delta)
            if offer_type == hot_invoice_offer_service.NOTIFICATION_TYPE:
                await hot_invoice_offer_service.mark_claimed_after_purchase(
                    db,
                    fixed_offer,
                    plan_code=plan.code,
                    period_days=switch_period,
                    base_price_kopeks=base_new_price,
                    price_kopeks=new_price,
                )
            elif offer_type == expired_subscription_offer_service.NOTIFICATION_TYPE:
                await expired_subscription_offer_service.mark_claimed_after_purchase(
                    db,
                    fixed_offer,
                    plan_code=plan.code,
                    period_days=switch_period,
                    base_price_kopeks=base_new_price,
                    price_kopeks=new_price,
                )

        elif tariff_op in ("renew", "switch_renew"):
            # switch_renew — кабинет: другой тариф на выбранный срок по полной
            # цене, с продлением текущей подписки (см. _create_cabinet_tariff_payment).
            switch_plan = tariff_op == "switch_renew"
            if switch_plan:
                active_sub = await _resolve_active_subscription(user)
            else:
                active_sub = await _resolve_renewable_subscription(user)
            if not active_sub or (not switch_plan and active_sub.plan_id != plan.id):
                logger.info(
                    "🔁 Автопокупка тарифа: нет совпадающей активной подписки для продления %s",
                    user.telegram_id,
                )
                return False
            price = await get_plan_price(db, plan.id, period_days, cohort=cohort)
            if fixed_offer_price is not None:
                price = fixed_offer_price
            if price is None or user.balance_kopeks < price:
                return False
            result = await finalize_tariff_renewal(
                db, user, active_sub, plan, period_days, price, switch_plan=switch_plan
            )
            if result is None:
                return False
            subscription, transaction, old_end_date = result
            if offer_type != renewal_autopay_service.OFFER_TYPE:
                await renewal_autopay_service.log_manual_renewal(
                    user,
                    plan_code=plan.code,
                    period_days=period_days,
                    price_kopeks=price,
                    action=renewal_autopay_service.ACTION_PAID_ONCE,
                )
            if offer_type == hot_invoice_offer_service.NOTIFICATION_TYPE:
                base_price = await get_plan_price(
                    db, plan.id, period_days, cohort=cohort
                )
                await hot_invoice_offer_service.mark_claimed_after_purchase(
                    db,
                    fixed_offer,
                    plan_code=plan.code,
                    period_days=period_days,
                    base_price_kopeks=int(base_price or price),
                    price_kopeks=price,
                )
            elif offer_type == expired_subscription_offer_service.NOTIFICATION_TYPE:
                base_price = await get_plan_price(
                    db, plan.id, period_days, cohort=cohort
                )
                await expired_subscription_offer_service.mark_claimed_after_purchase(
                    db,
                    fixed_offer,
                    plan_code=plan.code,
                    period_days=period_days,
                    base_price_kopeks=int(base_price or price),
                    price_kopeks=price,
                )

        else:  # purchase
            price = await get_plan_price(db, plan.id, period_days, cohort=cohort)
            if fixed_offer_price is not None:
                price = fixed_offer_price
            if price is None or user.balance_kopeks < price:
                return False
            result = await finalize_tariff_purchase(db, user, plan, period_days, price, bot=bot)
            if result is None:
                return False
            subscription, transaction, was_trial_conversion = result
            if offer_type in legacy_pro_offer_service.NOTIFICATION_TYPES:
                await legacy_pro_offer_service.mark_claimed_after_purchase(db, fixed_offer)
            elif offer_type == hot_invoice_offer_service.NOTIFICATION_TYPE:
                base_price = await get_plan_price(
                    db, plan.id, period_days, cohort=cohort
                )
                await hot_invoice_offer_service.mark_claimed_after_purchase(
                    db,
                    fixed_offer,
                    plan_code=plan.code,
                    period_days=period_days,
                    base_price_kopeks=int(base_price or price),
                    price_kopeks=price,
                )
            elif offer_type == expired_subscription_offer_service.NOTIFICATION_TYPE:
                base_price = await get_plan_price(
                    db, plan.id, period_days, cohort=cohort
                )
                await expired_subscription_offer_service.mark_claimed_after_purchase(
                    db,
                    fixed_offer,
                    plan_code=plan.code,
                    period_days=period_days,
                    base_price_kopeks=int(base_price or price),
                    price_kopeks=price,
                )
            elif offer_type == year_upsell_service.OFFER_TYPE:
                await year_upsell_service.record_purchase(
                    db, user, plan.code, price_kopeks=price, transaction_id=transaction.id,
                )
            else:
                await cold_solo_offer_service.mark_claimed_after_purchase(db, fixed_offer)
    except Exception as error:  # pragma: no cover - defensive logging
        logger.error(
            "❌ Автопокупка тарифа: ошибка оформления для пользователя %s: %s",
            user.telegram_id,
            error,
            exc_info=True,
        )
        return False

    # Выделенный IP из состава счёта — отдельным списанием после тарифа.
    if (
        subscription is not None
        and tariff_op in ("purchase", "renew", "switch_renew")
        and cart_data.get("dedicated_ip")
    ):
        await _apply_dedicated_ip_from_cart(
            db, user, subscription, period_days, cart_data.get("dedicated_ip_kopeks"), bot
        )

    if subscription is not None and transaction is not None:
        if tariff_op in ("renew", "switch_renew"):
            await record_subscription_renewal_event(
                db,
                user_id=user.id,
                subscription_id=subscription.id,
                transaction_id=transaction.id,
                amount_kopeks=transaction.amount_kopeks,
                occurred_at=transaction.completed_at or transaction.created_at,
                period_days=period_days,
                previous_end_date=old_end_date,
                new_end_date=subscription.end_date,
                payment_method=transaction.payment_method,
                balance_after=user.balance_kopeks,
                source="auto_tariff",
            )
        elif tariff_op == "purchase":
            await record_subscription_purchase_event(
                db,
                user_id=user.id,
                subscription_id=subscription.id,
                transaction_id=transaction.id,
                amount_kopeks=transaction.amount_kopeks,
                occurred_at=transaction.completed_at or transaction.created_at,
                period_days=period_days,
                was_trial_conversion=was_trial_conversion,
                payment_method=transaction.payment_method,
                source="auto_tariff",
                starts_at=subscription.start_date,
                ends_at=subscription.end_date,
            )

    await user_cart_service.delete_user_cart(user.id)
    await clear_subscription_checkout_draft(user.id)

    if bot and subscription is not None:
        period_label = format_period_description(period_days, getattr(user, "language", "ru"))
        await _notify_auto_tariff_success(
            bot, user, period_label, _cyber_monday_note(transaction, subscription)
        )

    logger.info(
        "✅ Автопокупка тарифа (%s) оформлена для пользователя %s",
        tariff_op,
        user.telegram_id,
    )
    return True


async def _apply_dedicated_ip_from_cart(
    db: AsyncSession,
    user: User,
    subscription: Subscription,
    period_days: int,
    price_kopeks,
    bot: Optional[Bot],
) -> None:
    from app.services import dedicated_ip_service

    price = _safe_int(price_kopeks) or dedicated_ip_service.price_for_period_kopeks(period_days)
    slot = await dedicated_ip_service.apply_after_tariff(
        db, user, subscription, period_days, price_kopeks=price, bot=bot
    )
    if slot is not None and bot is not None:
        from app.handlers.subscription.dedicated_ip import send_dedicated_ip_ready

        await send_dedicated_ip_ready(bot, user, slot)


async def _auto_dedicated_ip_purchase(
    db: AsyncSession,
    user: User,
    cart_data: dict,
    *,
    bot: Optional[Bot] = None,
) -> bool:
    """Отдельная покупка выделенного IP к действующей подписке после пополнения."""
    from app.database.crud.user import get_user_by_id
    from app.handlers.subscription.dedicated_ip import send_dedicated_ip_ready
    from app.services import dedicated_ip_service

    fresh_user = await get_user_by_id(db, user.id)
    if fresh_user is None:
        return False
    user = fresh_user
    subscription = user.subscription
    if not dedicated_ip_service.subscription_is_eligible(subscription):
        logger.info("🔒 Автопокупка IP: у пользователя %s нет подходящей подписки", user.telegram_id)
        return False

    # Цена — та, что была на счёте (за остаток дней на момент выставления).
    price = _safe_int(cart_data.get("total_price"))
    if price <= 0:
        price = dedicated_ip_service.price_for_remaining_kopeks(subscription.end_date)
    try:
        slot = await dedicated_ip_service.charge_and_apply(
            db, user, subscription, price_kopeks=price, source=cart_data.get("source"), bot=bot
        )
    except dedicated_ip_service.NoFreeSlotError:
        logger.warning("🔒 Автопокупка IP: пул пуст, деньги пользователя %s на балансе", user.telegram_id)
        await dedicated_ip_service._notify_user(bot, user, "DEDICATED_IP_SOLD_OUT_AFTER_PAYMENT", (
            "{e_warn} Свободные выделенные IP закончились, пока шла оплата.\n\n"
            "{amount} остались у тебя на балансе."
        ), amount=dedicated_ip_service.format_rub(price))
        await dedicated_ip_service.notify_low_stock_if_needed(db, bot, force=True)
        await user_cart_service.delete_user_cart(user.id)
        return False
    except dedicated_ip_service.InsufficientBalanceError:
        logger.info("🔒 Автопокупка IP: недостаточно средств у %s", user.telegram_id)
        return False

    await user_cart_service.delete_user_cart(user.id)
    if bot is not None:
        await send_dedicated_ip_ready(bot, user, slot)
    return True


async def _auto_tariff_purchase_from_snapshot(
    db: AsyncSession,
    user: User,
    snapshot: dict,
    *,
    bot: Optional[Bot] = None,
) -> bool:
    """Активация тарифа по зафиксированной в счёте разбивке (частичная оплата).

    Числа берутся из snapshot без пересчёта цены и повторной валидации оффера:
    пользователь получает ровно ту цену, на которую ему выставили счёт, даже если
    скидка истекла, пока счёт висел неоплаченным. Оффер расходуется здесь —
    в момент финальной активации, а не при выставлении счёта.
    """
    from app.database.crud.user import get_user_by_id
    from app.handlers.subscription.tariffs import (
        _mark_tariff_offer_claimed,
        _resolve_active_subscription,
        finalize_tariff_purchase,
    )
    from app.services.plan_pricing_service import get_plan_by_id

    plan_id = _safe_int(snapshot.get("plan_id"))
    period_days = _safe_int(snapshot.get("period_days"))
    price = _safe_int(snapshot.get("final_price_kopeks"))
    if plan_id <= 0 or period_days <= 0 or price <= 0:
        logger.warning(
            "🔁 Частичная оплата: некорректный snapshot у пользователя %s: %s",
            user.telegram_id, snapshot,
        )
        return False

    fresh_user = await get_user_by_id(db, user.id)
    if fresh_user is None:
        return False
    user = fresh_user

    plan = await get_plan_by_id(db, plan_id)
    if not plan or not plan.is_active:
        logger.warning("🔁 Частичная оплата: план %s недоступен", plan_id)
        return False

    # У пользователя уже есть активная платная подписка (например, второй счёт
    # по той же корзине) — не перепокупаем, деньги остаются на балансе.
    active_sub = await _resolve_active_subscription(user)
    if active_sub and not active_sub.is_trial:
        logger.info(
            "🔁 Частичная оплата: у пользователя %s уже активная подписка, пропуск",
            user.telegram_id,
        )
        return False

    # Баланс потратили, пока счёт висел (редкий кейс): стандартный fallback —
    # доплата остаётся на балансе, провайдер отправит «Вернуться к оформлению».
    if user.balance_kopeks < price:
        logger.info(
            "🔁 Частичная оплата: недостаточно средств у %s (%s < %s)",
            user.telegram_id, user.balance_kopeks, price,
        )
        return False

    try:
        result = await finalize_tariff_purchase(db, user, plan, period_days, price, bot=bot)
    except Exception as error:  # pragma: no cover - defensive logging
        logger.error(
            "❌ Частичная оплата: ошибка оформления для пользователя %s: %s",
            user.telegram_id, error, exc_info=True,
        )
        return False
    if result is None:
        return False
    subscription, transaction, was_trial_conversion = result

    if snapshot.get("dedicated_ip"):
        await _apply_dedicated_ip_from_cart(
            db, user, subscription, period_days, snapshot.get("dedicated_ip_kopeks"), bot
        )

    offer_id = _safe_int(snapshot.get("offer_id"))
    if offer_id > 0:
        try:
            from app.database.crud.discount_offer import get_offer_by_id

            offer = await get_offer_by_id(db, offer_id)
            if offer is not None:
                await _mark_tariff_offer_claimed(
                    db,
                    offer,
                    plan_code=plan.code,
                    period_days=period_days,
                    base_price_kopeks=_safe_int(
                        snapshot.get("base_price_kopeks"), price
                    ),
                    price_kopeks=price,
                )
        except Exception as error:
            logger.warning(
                "🔁 Частичная оплата: не удалось отметить оффер %s использованным: %s",
                offer_id, error,
            )

    if snapshot.get("year_upsell"):
        await year_upsell_service.record_purchase(
            db, user, plan.code, price_kopeks=price, transaction_id=transaction.id,
        )

    await record_subscription_purchase_event(
        db,
        user_id=user.id,
        subscription_id=subscription.id,
        transaction_id=transaction.id,
        amount_kopeks=transaction.amount_kopeks,
        occurred_at=transaction.completed_at or transaction.created_at,
        period_days=period_days,
        was_trial_conversion=was_trial_conversion,
        payment_method=transaction.payment_method,
        source="auto_tariff",
        starts_at=subscription.start_date,
        ends_at=subscription.end_date,
    )

    # Корзину удаляем только если она про эту же покупку — не затираем более
    # новую корзину, собранную пока счёт ждал оплаты.
    try:
        cart_data = await user_cart_service.get_user_cart(user.id) or {}
        if (
            cart_data.get("cart_mode") == "tariff"
            and _safe_int(cart_data.get("plan_id")) == plan_id
            and _safe_int(cart_data.get("period_days")) == period_days
        ):
            await user_cart_service.delete_user_cart(user.id)
            await clear_subscription_checkout_draft(user.id)
    except Exception:
        pass

    if bot:
        period_label = format_period_description(period_days, getattr(user, "language", "ru"))
        await _notify_auto_tariff_success(
            bot, user, period_label, _cyber_monday_note(transaction, subscription)
        )

    logger.info(
        "✅ Частичная оплата: тариф %s/%sд оформлен для пользователя %s (цена %s, счёт %s)",
        plan.code, period_days, user.telegram_id,
        price, _safe_int(snapshot.get("invoice_amount_kopeks")),
    )
    return True


_INVOICE_SELECTION_KEYS = ("cart_mode", "tariff_op", "plan_id", "period_days")
_CART_OFFER_KEYS = ("offer_type", "offer_id", "price_override_kopeks", "year_upsell")


def _cart_from_paid_invoice(cart_data: dict, snapshot: dict) -> dict:
    """Тариф и период берём из оплаченного счёта, а не из текущей корзины.

    Корзина в Redis одна на пользователя: если после выставления счёта человек
    открыл другой период (бот выставил новый счёт и перезаписал корзину), а
    оплатил старую страницу, купить нужно то, что было в оплаченном счёте.
    Оффер в корзине относится к новому выбору, поэтому при расхождении его
    не применяем: цена считается по прайсу, а если денег не хватит, сумма
    останется на балансе.
    """
    cart_data = dict(cart_data)
    if snapshot.get("cart_mode") != "tariff":
        return cart_data
    selection = {key: snapshot.get(key) for key in _INVOICE_SELECTION_KEYS if snapshot.get(key) is not None}
    if not selection.get("plan_id") or not selection.get("period_days"):
        return cart_data
    if any(cart_data.get(key) != value for key, value in selection.items()):
        logger.warning(
            "🔁 Автопокупка: оплачен счёт на %s, а в корзине уже %s — оформляем по счёту",
            selection,
            {key: cart_data.get(key) for key in _INVOICE_SELECTION_KEYS},
        )
        for key in _CART_OFFER_KEYS:
            cart_data.pop(key, None)
        cart_data.pop("plan_code", None)
        cart_data.update(selection)
    if "year_upsell" in snapshot and bool(snapshot.get("year_upsell")) != bool(cart_data.get("year_upsell")):
        # Тот же тариф и срок со скидкой «год вместо месяца» и без неё: цена —
        # как в оплаченном счёте, а не в последней корзине.
        for key in _CART_OFFER_KEYS:
            cart_data.pop(key, None)
        if snapshot.get("year_upsell") and snapshot.get("price_override_kopeks"):
            cart_data.update(
                {
                    "offer_type": year_upsell_service.OFFER_TYPE,
                    "price_override_kopeks": snapshot.get("price_override_kopeks"),
                    "year_upsell": True,
                }
            )
    return cart_data


async def auto_purchase_saved_cart_after_topup(
    db: AsyncSession,
    user: User,
    *,
    bot: Optional[Bot] = None,
    checkout_snapshot: Optional[dict] = None,
) -> bool:
    """Attempts to automatically purchase a subscription from a saved cart."""

    if not user or not getattr(user, "id", None):
        return False
    bot = bot_for_user(user, bot)

    # Счёт с зафиксированной разбивкой (частичная оплата тарифа) самодостаточен:
    # активируем по его числам даже если Redis-корзина уже истекла.
    if checkout_snapshot and checkout_snapshot.get("kind") == "tariff_purchase":
        return await _auto_tariff_purchase_from_snapshot(
            db, user, checkout_snapshot, bot=bot
        )

    cart_data = await user_cart_service.get_user_cart(user.id)
    if not cart_data:
        if not settings.is_auto_purchase_after_topup_enabled():
            return False
        return False

    # Состав оплаченного счёта (выделенный IP) — из снимка в metadata счёта, а не
    # из текущей корзины: человек мог переключить IP и оплатить старую страницу.
    if checkout_snapshot and checkout_snapshot.get("kind") == "cart_composition":
        cart_data = _cart_from_paid_invoice(cart_data, checkout_snapshot)
        if checkout_snapshot.get("dedicated_ip"):
            cart_data["dedicated_ip"] = True
            cart_data["dedicated_ip_kopeks"] = checkout_snapshot.get("dedicated_ip_kopeks")
        else:
            cart_data.pop("dedicated_ip", None)
            cart_data.pop("dedicated_ip_kopeks", None)
            if (cart_data.get("cart_mode") or cart_data.get("mode")) == "dedicated_ip":
                return False

    # Явные intent-корзины (пользователь нажал "оплатить") обрабатываем всегда,
    # даже если AUTO_PURCHASE_AFTER_TOPUP_ENABLED выключен
    is_intent = cart_data.get("intent", False)
    if not is_intent and not settings.is_auto_purchase_after_topup_enabled():
        return False

    logger.info(
        "🔁 Автопокупка: обнаружена сохранённая корзина у пользователя %s (intent=%s)",
        user.telegram_id,
        is_intent,
    )

    cart_mode = cart_data.get("cart_mode") or cart_data.get("mode")
    if cart_mode == "extend":
        return await _auto_extend_subscription(db, user, cart_data, bot=bot)
    elif cart_mode == "add_devices":
        return await _auto_add_devices(db, user, cart_data, bot=bot)
    elif cart_mode == "tariff":
        return await _auto_tariff_purchase(db, user, cart_data, bot=bot)
    elif cart_mode == "dedicated_ip":
        return await _auto_dedicated_ip_purchase(db, user, cart_data, bot=bot)

    try:
        prepared = await _prepare_auto_purchase(db, user, cart_data)
    except PurchaseValidationError as error:
        logger.error(
            "❌ Автопокупка: ошибка валидации корзины пользователя %s: %s",
            user.telegram_id,
            error,
        )
        return False
    except Exception as error:  # pragma: no cover - defensive logging
        logger.error(
            "❌ Автопокупка: непредвиденная ошибка при подготовке корзины %s: %s",
            user.telegram_id,
            error,
            exc_info=True,
        )
        return False

    if prepared is None:
        return False

    pricing = prepared.pricing
    selection = prepared.selection

    if pricing.final_total <= 0:
        logger.warning(
            "❌ Автопокупка: итоговая сумма для пользователя %s некорректна (%s)",
            user.telegram_id,
            pricing.final_total,
        )
        return False

    if user.balance_kopeks < pricing.final_total:
        logger.info(
            "🔁 Автопокупка: у пользователя %s недостаточно средств (%s < %s)",
            user.telegram_id,
            user.balance_kopeks,
            pricing.final_total,
        )
        return False

    purchase_service = prepared.service

    try:
        purchase_result = await purchase_service.submit_purchase(
            db,
            prepared.context,
            pricing,
        )
    except PurchaseBalanceError:
        logger.info(
            "🔁 Автопокупка: баланс пользователя %s изменился и стал недостаточным",
            user.telegram_id,
        )
        return False
    except PurchaseValidationError as error:
        logger.error(
            "❌ Автопокупка: не удалось подтвердить корзину пользователя %s: %s",
            user.telegram_id,
            error,
        )
        return False
    except Exception as error:  # pragma: no cover - defensive logging
        logger.error(
            "❌ Автопокупка: ошибка оформления подписки для пользователя %s: %s",
            user.telegram_id,
            error,
            exc_info=True,
        )
        return False

    await user_cart_service.delete_user_cart(user.id)
    await clear_subscription_checkout_draft(user.id)

    subscription = purchase_result.get("subscription")
    transaction = purchase_result.get("transaction")
    was_trial_conversion = purchase_result.get("was_trial_conversion", False)
    with use_brand_for_user(user):
        texts = get_texts(getattr(user, "language", "ru"))

        if bot:
            try:
                notification_service = AdminNotificationService(bot)
                await notification_service.send_subscription_purchase_notification(
                    db,
                    user,
                    subscription,
                    transaction,
                    selection.period.days,
                    was_trial_conversion,
                    record_event=False,
                )
            except Exception as error:  # pragma: no cover - defensive logging
                logger.error(
                    "⚠️ Автопокупка: не удалось отправить уведомление админам (%s): %s",
                    user.telegram_id,
                    error,
                )

            try:
                full_message = format_subscription_purchase_success(
                    plan=subscription_plan_name(subscription),
                    period=selection.period.days,
                    end_date=getattr(subscription, "end_date", None),
                )

                keyboard = build_success_management_keyboard()

                await bot.send_message(
                    chat_id=user.telegram_id,
                    text=full_message,
                    reply_markup=keyboard,
                    parse_mode="HTML",
                )
            except Exception as error:  # pragma: no cover - defensive logging
                logger.error(
                    "⚠️ Автопокупка: не удалось уведомить пользователя %s: %s",
                    user.telegram_id,
                    error,
                )

    logger.info(
        "✅ Автопокупка: подписка на %s дней оформлена для пользователя %s",
        selection.period.days,
        user.telegram_id,
    )

    return True


__all__ = ["auto_purchase_saved_cart_after_topup"]
