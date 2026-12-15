"""Стирание аккаунта по запросу пользователя (POST /api/users/{id}/erase).

Порядок (openspec add-account-erase, D2/D10): отмена рекуррентов у провайдеров →
Remnawave → одна транзакция БД. Строка users не удаляется, а обезличивается:
на неё ссылаются платёжные таблицы (user_id NOT NULL без ondelete).
"""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import delete, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.crud.onepayment import (
    deactivate_onepayment_binding,
    get_active_onepayment_binding_for_user,
)
from app.database.crud.platega import get_active_platega_subscription_for_user
from app.database.crud.device_link import get_device_link, get_subscription_by_device_id
from app.database.crud.trial_usage_hash import add_hash
from app.database.models import (
    Base,
    ButtonClickLog,
    CabinetOtp,
    DeviceBindingCode,
    DeviceLink,
    OnePaymentBinding,
    PollAnswer,
    PollResponse,
    Subscription,
    SubscriptionStatus,
    SupportAuditLog,
    Ticket,
    TicketMessage,
    TrialUsageHash,
    User,
    UserStatus,
)
from app.external.remnawave_api import RemnaWaveAPIError
from app.services.dedicated_ip_service import get_user_slot, release_slot

logger = logging.getLogger(__name__)


class AccountEraseError(Exception):
    pass


# Колонки users, которые переживают стирание; остальные сбрасываются в default/NULL.
# promo_group_id: не персональные данные, а в Postgres колонка NOT NULL (universal_migration).
KEEP_USER_COLUMNS = frozenset(
    {"id", "status", "created_at", "updated_at", "balance_kopeks", "has_had_paid_subscription", "promo_group_id"}
)

# D3: все таблицы с FK на users.id / subscriptions.id. Строка users остаётся,
# поэтому ondelete=CASCADE не срабатывает: delete-таблицы чистятся явно.
# keep — деньги и учёт, записи админов, данные, нужные другим пользователям.
KEEP_TABLES = frozenset(
    {
        "advertising_campaign_registrations",
        "advertising_campaigns",
        "aurapay_payments",
        "bot_owners",
        "bot_stars_topups",
        "broadcast_history",
        "cloudpayments_payments",
        "copycat_bots",
        "cryptobot_payments",
        "dedicated_ip_slots",
        "heleket_payments",
        "mulenpay_payments",
        "onepayment_bindings",
        "onepayment_payments",
        "pal24_payments",
        "partner_link_redemptions",
        "payment_routing_log",
        "pinned_messages",
        "platega_payments",
        "platega_subscriptions",
        "polls",
        "promo_offer_templates",
        "promocode_uses",
        "promocodes",
        "ray_prize_claims",
        "ray_transactions",
        "referral_contest_events",
        "referral_contests",
        "referral_earnings",
        "renewal_autopay_events",
        "smerch_payments",
        "subscription_conversions",
        "subscription_events",
        "subscription_servers",
        "subscriptions",
        "support_audit_logs",
        "transactions",
        "user_messages",
        "users",
        "wata_payments",
        "welcome_texts",
        "withdrawal_requests",
        "year_upsell_events",
        "yookassa_payments",
    }
)

# Порядок важен: дочерние строки раньше родительских.
DELETE_TABLES = (
    "ticket_messages",
    "tickets",
    "poll_responses",
    "feedbacks",
    "android_rate_request_clicks",
    "sent_notifications",
    "cabinet_notifications",
    "subscription_temporary_access",
    "promo_offer_logs",
    "discount_offers",
    "giveaway_entries",
    "contest_attempts",
    "user_daily_traffic_usage",
    "user_promo_groups",
    "user_oauth_identities",
    "ad_campaign_visits",
    "interactive_notification_logs",
    "share_tokens",
    "device_binding_codes",
    "device_links",
    "apple_iap_transactions",
)

# Сырые ответы и метаданные провайдеров в сохраняемых платёжных таблицах.
PAYMENT_PAYLOAD_COLUMNS = ("metadata_json", "callback_payload", "last_callback_payload")

# Персональные колонки keep-таблиц (у всех есть user_id).
PERSONAL_COLUMNS = {
    "cloudpayments_payments": {
        "email": None,
        "card_first_six": None,
        "card_last_four": None,
        "card_type": None,
        "card_exp_date": None,
        "token": None,
    },
    "pal24_payments": {"payer_account": None},
    "ray_prize_claims": {"contact": None},
    "withdrawal_requests": {"details": ""},
    "bot_owners": {"trc20_address": None},
    "onepayment_bindings": {"token": ""},
}


def reset_value(column):
    default = column.default
    return default.arg if default is not None and default.is_scalar else None


async def erase_user(db: AsyncSession, user_id: int) -> bool:
    """False — пользователя нет. AccountEraseError — стереть не удалось (503)."""
    user = await db.get(User, user_id)
    if user is None:
        return False
    if user.status == UserStatus.ERASED.value:
        return True

    if settings.get_trial_hash_secret() is None:
        raise AccountEraseError("TRIAL_HASH_SECRET is not configured")

    await _cancel_recurring(db, user.id)
    if user.remnawave_uuid:
        await _delete_from_remnawave(user.remnawave_uuid)

    try:
        # Параллельное стирание того же пользователя ждёт здесь и выходит по статусу.
        user = (
            await db.execute(
                select(User).where(User.id == user_id).with_for_update().execution_options(populate_existing=True)
            )
        ).scalar_one()
        if user.status == UserStatus.ERASED.value:
            await db.rollback()
            return True
        await _erase_in_db(db, user)
        await db.commit()
    except Exception as error:
        await db.rollback()
        logger.exception("Стирание пользователя %s: ошибка БД", user_id)
        raise AccountEraseError("database error") from error

    logger.info("🧹 Пользователь %s стёрт по запросу", user_id)
    return True


async def remove_device(db: AsyncSession, device_id: str) -> None:
    """D9: устройство гостя уходит с чужой подписки; аккаунт и подписка владельца не меняются.

    Нет привязки — ничего не делаем. AccountEraseError — 503, БД не тронута.
    """
    if await get_device_link(db, device_id) is None:
        return
    if settings.get_trial_hash_secret() is None:
        raise AccountEraseError("TRIAL_HASH_SECRET is not configured")

    subscription = await get_subscription_by_device_id(db, device_id)
    owner_uuid = subscription.user.remnawave_uuid if subscription and subscription.user else None
    if owner_uuid:
        from app.services.remnawave_service import RemnaWaveService

        try:
            async with RemnaWaveService().get_api_client() as api:
                removed = await api.remove_device(owner_uuid, device_id)
        except Exception as error:
            logger.exception("Удаление устройства %s: ошибка Remnawave", device_id)
            raise AccountEraseError("remnawave error") from error
        if not removed:
            raise AccountEraseError("remnawave: device not removed")

    try:
        await add_hash(db, TrialUsageHash.KIND_DEVICE, device_id)
        await db.execute(delete(DeviceLink).where(DeviceLink.device_id == device_id))
        await db.execute(
            update(DeviceBindingCode).where(DeviceBindingCode.used_device_id == device_id).values(used_device_id=None)
        )
        await db.commit()
    except Exception as error:
        await db.rollback()
        logger.exception("Удаление устройства %s: ошибка БД", device_id)
        raise AccountEraseError("database error") from error
    logger.info("🧹 Устройство %s удалено по запросу", device_id)


async def _delete_from_remnawave(uuid: str) -> None:
    from app.services.remnawave_service import RemnaWaveService

    try:
        async with RemnaWaveService().get_api_client() as api:
            if not await api.reset_user_devices(uuid):
                raise AccountEraseError("remnawave: HWID devices not deleted")
            try:
                deleted = await api.delete_user(uuid)
            except RemnaWaveAPIError as error:
                if error.status_code != 404:
                    raise
                deleted = True
    except AccountEraseError:
        raise
    except Exception as error:
        logger.exception("Стирание: Remnawave не удалил пользователя %s", uuid)
        raise AccountEraseError("remnawave error") from error
    if not deleted:
        raise AccountEraseError("remnawave: user not deleted")


async def _cancel_recurring(db: AsyncSession, user_id: int) -> None:
    """Любая ошибка → AccountEraseError (503) до обращения к Remnawave."""
    try:
        await _cancel_recurring_unsafe(db, user_id)
    except AccountEraseError:
        raise
    except Exception as error:
        await db.rollback()
        logger.exception("Стирание пользователя %s: ошибка отмены рекуррентных платежей", user_id)
        raise AccountEraseError("recurring payments not cancelled") from error


async def _cancel_recurring_unsafe(db: AsyncSession, user_id: int) -> None:
    """Platega — отмена у провайдера; у 1Payment API отмены нет, токен просто гасим."""
    platega = await get_active_platega_subscription_for_user(db, user_id)
    if platega is not None:
        from app.services.payment_service import PaymentService

        cancelled = await PaymentService().cancel_platega_subscription(
            db, subscription_id=platega.id, user_id=user_id
        )
        if not cancelled:
            raise AccountEraseError("platega: subscription not cancelled")

    binding = await get_active_onepayment_binding_for_user(db, user_id)
    if binding is not None:
        await deactivate_onepayment_binding(db, binding, status=OnePaymentBinding.STATUS_CANCELLED)


async def _erase_in_db(db: AsyncSession, user: User) -> None:
    subscription = (
        await db.execute(select(Subscription).where(Subscription.user_id == user.id))
    ).scalar_one_or_none()
    subscription_id = subscription.id if subscription is not None else None

    device_ids = (
        await db.execute(select(DeviceLink.device_id).where(DeviceLink.subscription_id == subscription_id))
    ).scalars().all()
    for device_id in device_ids:
        await add_hash(db, TrialUsageHash.KIND_DEVICE, device_id)
    if user.telegram_id is not None:
        await add_hash(db, TrialUsageHash.KIND_TELEGRAM, user.telegram_id)
        # Без FK: button_click_logs.user_id — это Telegram id.
        await db.execute(delete(ButtonClickLog).where(ButtonClickLog.user_id == user.telegram_id))
        # Логи и воронки, где Telegram id записан и без user_id.
        for table in Base.metadata.tables.values():
            if table.name != "users" and "telegram_id" in table.c:
                await db.execute(delete(table).where(table.c.telegram_id == user.telegram_id))
    if user.email:
        await db.execute(delete(CabinetOtp).where(CabinetOtp.email == user.email))

    # Строки, которые ссылаются на удаляемое, но не на пользователя напрямую.
    tickets = select(Ticket.id).where(Ticket.user_id == user.id)
    await db.execute(update(SupportAuditLog).where(SupportAuditLog.ticket_id.in_(tickets)).values(ticket_id=None))
    await db.execute(delete(TicketMessage).where(TicketMessage.ticket_id.in_(tickets)))
    responses = select(PollResponse.id).where(PollResponse.user_id == user.id)
    await db.execute(delete(PollAnswer).where(PollAnswer.response_id.in_(responses)))

    for name in DELETE_TABLES:
        table = Base.metadata.tables[name]
        conditions = [
            fk.parent == (user.id if fk.column.table.name == "users" else subscription_id)
            for fk in table.foreign_keys
            if fk.column.table.name == "users"
            or (fk.column.table.name == "subscriptions" and subscription_id is not None)
        ]
        # Без подписки у таблиц только с FK на subscriptions условий нет: or_() без
        # аргументов дал бы DELETE без WHERE по всем пользователям.
        if conditions:
            await db.execute(delete(table).where(or_(*conditions)))

    for name, values in PERSONAL_COLUMNS.items():
        table = Base.metadata.tables[name]
        await db.execute(update(table).where(table.c.user_id == user.id).values(**values))
    for name in sorted(KEEP_TABLES):
        table = Base.metadata.tables[name]
        payload = {column: None for column in PAYMENT_PAYLOAD_COLUMNS if column in table.c}
        if payload and "user_id" in table.c:
            await db.execute(update(table).where(table.c.user_id == user.id).values(**payload))

    if subscription is not None:
        subscription.subscription_url = None
        subscription.subscription_crypto_link = None
        subscription.remnawave_short_uuid = None
        subscription.status = SubscriptionStatus.EXPIRED.value
        subscription.end_date = datetime.utcnow()
        subscription.autopay_enabled = False

    for column in User.__table__.columns:
        if column.name not in KEEP_USER_COLUMNS:
            setattr(user, column.key, reset_value(column))
    user.status = UserStatus.ERASED.value

    slot = await get_user_slot(db, user.id)
    if slot is not None:
        # release_slot коммитит сам — поэтому последним шагом, вместе со всем стиранием.
        # Панель не синхронизируем: пользователь в Remnawave уже удалён.
        await release_slot(db, slot, reason="стирание аккаунта", sync_panel=False)
