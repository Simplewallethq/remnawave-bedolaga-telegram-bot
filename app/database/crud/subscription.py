import logging
from datetime import datetime, timedelta
from typing import Iterable, Optional, List, Tuple
from sqlalchemy import select, and_, func, delete
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database.models import (
    Subscription,
    SubscriptionStatus,
    User,
    SubscriptionServer,
    PromoGroup,
    UserPromoGroup,
)
from app.database.crud.notification import clear_notifications
from app.utils.pricing_utils import calculate_months_from_days, get_remaining_months
from app.config import settings
from app.utils.timezone import format_local_datetime

logger = logging.getLogger(__name__)


async def get_subscription_by_user_id(db: AsyncSession, user_id: int) -> Optional[Subscription]:
    result = await db.execute(
        select(Subscription)
        .options(selectinload(Subscription.user))
        .where(Subscription.user_id == user_id)
        .order_by(Subscription.created_at.desc())
        .limit(1) 
    )
    subscription = result.scalar_one_or_none()
    
    if subscription:
        logger.info(f"🔍 Загружена подписка {subscription.id} для пользователя {user_id}, статус: {subscription.status}")
        subscription = await check_and_update_subscription_status(db, subscription)
    
    return subscription


async def get_subscription_by_short_uuid(
    db: AsyncSession, short_uuid: str
) -> Optional[Subscription]:
    """Подписка по short uuid из панели remnawave (хвост ссылки /sub/<code>).

    Колонка не уникальна на уровне БД, поэтому дубли не роняют запрос:
    берём самую свежую и пишем предупреждение.
    """
    if not short_uuid:
        return None

    result = await db.execute(
        select(Subscription)
        .options(selectinload(Subscription.user))
        .where(Subscription.remnawave_short_uuid == short_uuid)
        .order_by(Subscription.id.desc())
        .limit(2)
    )
    subscriptions = result.scalars().all()
    if not subscriptions:
        return None
    if len(subscriptions) > 1:
        logger.warning(
            "⚠️ Найдено несколько подписок с remnawave_short_uuid=%s, беру %s",
            short_uuid,
            subscriptions[0].id,
        )
    return subscriptions[0]


async def create_trial_subscription(
    db: AsyncSession,
    user_id: int,
    duration_days: int = None,
    traffic_limit_gb: int = None,
    device_limit: Optional[int] = None,
    squad_uuid: str = None
) -> Subscription:
    
    duration_days = duration_days or settings.TRIAL_DURATION_DAYS
    traffic_limit_gb = traffic_limit_gb or settings.TRIAL_TRAFFIC_LIMIT_GB
    if device_limit is None:
        device_limit = settings.TRIAL_DEVICE_LIMIT
    if not squad_uuid:
        try:
            from app.database.crud.server_squad import get_random_trial_squad_uuid

            squad_uuid = await get_random_trial_squad_uuid(db)

            if squad_uuid:
                logger.debug(
                    "Выбран сквад %s для триальной подписки пользователя %s",
                    squad_uuid,
                    user_id,
                )
        except Exception as error:
            logger.error(
                "Не удалось получить сквад для триальной подписки пользователя %s: %s",
                user_id,
                error,
            )

    end_date = datetime.utcnow() + timedelta(days=duration_days)

    subscription = Subscription(
        user_id=user_id,
        status=SubscriptionStatus.ACTIVE.value,
        is_trial=True,
        start_date=datetime.utcnow(),
        end_date=end_date,
        traffic_limit_gb=traffic_limit_gb,
        device_limit=device_limit,
        connected_squads=[squad_uuid] if squad_uuid else [],
        autopay_enabled=settings.is_autopay_enabled_by_default(),
        autopay_days_before=settings.DEFAULT_AUTOPAY_DAYS_BEFORE,
    )
    
    db.add(subscription)
    await db.commit()
    await db.refresh(subscription)

    logger.info(f"🎁 Создана триальная подписка для пользователя {user_id}")

    if squad_uuid:
        try:
            from app.database.crud.server_squad import (
                get_server_ids_by_uuids,
                add_user_to_servers,
            )

            server_ids = await get_server_ids_by_uuids(db, [squad_uuid])
            if server_ids:
                await add_user_to_servers(db, server_ids)
                logger.info(
                    "📈 Обновлен счетчик пользователей для триального сквада %s",
                    squad_uuid,
                )
            else:
                logger.warning(
                    "⚠️ Не удалось найти серверы для обновления счетчика (сквад %s)",
                    squad_uuid,
                )
        except Exception as error:
            logger.error(
                "⚠️ Ошибка обновления счетчика пользователей для триального сквада %s: %s",
                squad_uuid,
                error,
            )

    return subscription


async def create_trial_denied_subscription(
    db: AsyncSession,
    user_id: int,
    device_limit: Optional[int] = None,
) -> Subscription:
    """Create a placeholder subscription when a trial is denied.

    Used when registration happens via a device_id that was already linked to
    some subscription before — the user must not get another trial. No trial is
    granted and no RemnaWave user is created (there is no VPN access). The
    subscription is created as disabled/expired with ``used_trial_failed=True``
    so the API (GET /api/devices/{id}/subscription) can report the denial.
    """
    if device_limit is None:
        device_limit = settings.TRIAL_DEVICE_LIMIT

    now = datetime.utcnow()

    subscription = Subscription(
        user_id=user_id,
        status=SubscriptionStatus.DISABLED.value,
        is_trial=False,
        used_trial_failed=True,
        start_date=now,
        end_date=now,
        traffic_limit_gb=0,
        device_limit=device_limit,
        connected_squads=[],
        autopay_enabled=settings.is_autopay_enabled_by_default(),
        autopay_days_before=settings.DEFAULT_AUTOPAY_DAYS_BEFORE,
    )

    db.add(subscription)
    await db.commit()
    await db.refresh(subscription)

    logger.info(
        "🚫 Триал отклонён (устройство уже использовалось): создана пустая подписка для пользователя %s",
        user_id,
    )

    return subscription


async def create_paid_subscription(
    db: AsyncSession,
    user_id: int,
    duration_days: int,
    traffic_limit_gb: int = 0,
    device_limit: Optional[int] = None,
    connected_squads: List[str] = None,
    update_server_counters: bool = False,
) -> Subscription:

    end_date = datetime.utcnow() + timedelta(days=duration_days)
    
    if device_limit is None:
        device_limit = settings.DEFAULT_DEVICE_LIMIT

    subscription = Subscription(
        user_id=user_id,
        status=SubscriptionStatus.ACTIVE.value,
        is_trial=False,
        start_date=datetime.utcnow(),
        end_date=end_date,
        traffic_limit_gb=traffic_limit_gb,
        device_limit=device_limit,
        connected_squads=connected_squads or [],
        autopay_enabled=settings.is_autopay_enabled_by_default(),
        autopay_days_before=settings.DEFAULT_AUTOPAY_DAYS_BEFORE,
    )
    
    db.add(subscription)
    await db.commit()
    await db.refresh(subscription)
    
    logger.info(f"💎 Создана платная подписка для пользователя {user_id}, ID: {subscription.id}, статус: {subscription.status}")

    squad_uuids = list(connected_squads or [])
    if update_server_counters and squad_uuids:
        try:
            from app.database.crud.server_squad import (
                get_server_ids_by_uuids,
                add_user_to_servers,
            )

            server_ids = await get_server_ids_by_uuids(db, squad_uuids)
            if server_ids:
                await add_user_to_servers(db, server_ids)
                logger.info(
                    "📈 Обновлен счетчик пользователей для платной подписки пользователя %s (сквады: %s)",
                    user_id,
                    squad_uuids,
                )
            else:
                logger.warning(
                    "⚠️ Не удалось найти серверы для обновления счетчика платной подписки пользователя %s (сквады: %s)",
                    user_id,
                    squad_uuids,
                )
        except Exception as error:
            logger.error(
                "⚠️ Ошибка обновления счетчика пользователей серверов для платной подписки пользователя %s: %s",
                user_id,
                error,
            )

    return subscription


async def create_partner_subscription(
    db: AsyncSession,
    user_id: int,
    end_date: datetime,
    *,
    device_limit: Optional[int] = None,
    connected_squads: Optional[List[str]] = None,
    commit: bool = True,
) -> Subscription:
    """Создаёт partner-подписку: безлимит трафика, явный end_date, флаг is_partner=True.

    Активируется при редемпции VIP-ссылки от партнёра (через kazApi). Не имеет
    triale-флага и автоплатежа. Sync в Remnawave — обязанность вызывающего кода.
    """

    if device_limit is None:
        device_limit = settings.DEFAULT_DEVICE_LIMIT

    subscription = Subscription(
        user_id=user_id,
        status=SubscriptionStatus.ACTIVE.value,
        is_trial=False,
        is_partner=True,
        start_date=datetime.utcnow(),
        end_date=end_date,
        traffic_limit_gb=0,
        device_limit=device_limit,
        connected_squads=connected_squads or [],
        autopay_enabled=False,
        autopay_days_before=settings.DEFAULT_AUTOPAY_DAYS_BEFORE,
    )

    db.add(subscription)
    if commit:
        await db.commit()
        await db.refresh(subscription)
    else:
        await db.flush()

    logger.info(
        "🤝 Создана partner-подписка для пользователя %s, ID=%s, end_date=%s",
        user_id,
        subscription.id,
        end_date,
    )

    return subscription


async def replace_subscription(
    db: AsyncSession,
    subscription: Subscription,
    *,
    duration_days: int,
    traffic_limit_gb: int,
    device_limit: int,
    connected_squads: List[str],
    is_trial: bool,
    is_partner: bool = False,
    autopay_enabled: Optional[bool] = None,
    autopay_days_before: Optional[int] = None,
    update_server_counters: bool = False,
    commit: bool = True,
) -> Subscription:
    """Перезаписывает параметры существующей подписки пользователя."""

    current_time = datetime.utcnow()
    old_squads = set(subscription.connected_squads or [])
    new_squads = set(connected_squads or [])

    new_autopay_enabled = (
        subscription.autopay_enabled
        if autopay_enabled is None
        else autopay_enabled
    )
    new_autopay_days_before = (
        subscription.autopay_days_before
        if autopay_days_before is None
        else autopay_days_before
    )

    subscription.status = SubscriptionStatus.ACTIVE.value
    subscription.is_trial = is_trial
    subscription.is_partner = is_partner
    subscription.start_date = current_time
    subscription.end_date = current_time + timedelta(days=duration_days)
    subscription.traffic_limit_gb = traffic_limit_gb
    subscription.traffic_used_gb = 0.0
    subscription.device_limit = device_limit
    subscription.connected_squads = list(new_squads)
    subscription.subscription_url = None
    subscription.subscription_crypto_link = None
    subscription.remnawave_short_uuid = None
    subscription.autopay_enabled = new_autopay_enabled
    subscription.autopay_days_before = new_autopay_days_before
    subscription.updated_at = current_time

    if commit:
        await db.commit()
        await db.refresh(subscription)
    else:
        await db.flush()

    if update_server_counters:
        try:
            from app.database.crud.server_squad import (
                add_user_to_servers,
                get_server_ids_by_uuids,
                remove_user_from_servers,
            )

            squads_to_remove = old_squads - new_squads
            squads_to_add = new_squads - old_squads

            if squads_to_remove:
                server_ids = await get_server_ids_by_uuids(db, list(squads_to_remove))
                if server_ids:
                    await remove_user_from_servers(db, sorted(server_ids))

            if squads_to_add:
                server_ids = await get_server_ids_by_uuids(db, list(squads_to_add))
                if server_ids:
                    await add_user_to_servers(db, sorted(server_ids))

            logger.info(
                "♻️ Обновлены параметры подписки %s: удалено сквадов %s, добавлено %s",
                subscription.id,
                len(squads_to_remove),
                len(squads_to_add),
            )
        except Exception as error:
            logger.error(
                "⚠️ Ошибка обновления счетчиков серверов при замене подписки %s: %s",
                subscription.id,
                error,
            )

    return subscription


async def extend_subscription(
    db: AsyncSession,
    subscription: Subscription,
    days: int
) -> Subscription:
    current_time = datetime.utcnow()

    logger.info(f"🔄 Продление подписки {subscription.id} на {days} дней")
    logger.info(f"📊 Текущие параметры: статус={subscription.status}, окончание={subscription.end_date}")

    # НОВОЕ: Вычисляем бонусные дни от триала ДО изменения end_date
    bonus_days = 0
    if subscription.is_trial and settings.TRIAL_ADD_REMAINING_DAYS_TO_PAID:
        # Вычисляем остаток триала
        if subscription.end_date and subscription.end_date > current_time:
            remaining = subscription.end_date - current_time
            if remaining.total_seconds() > 0:
                bonus_days = max(0, remaining.days)
                logger.info(
                    "🎁 Обнаружен остаток триала: %s дней для подписки %s",
                    bonus_days,
                    subscription.id,
                )

    # Применяем продление с учетом бонусных дней
    total_days = days + bonus_days

    if days < 0:
        subscription.end_date = subscription.end_date + timedelta(days=days)
        logger.info(
            "📅 Срок подписки уменьшен на %s дней, новая дата окончания: %s",
            abs(days),
            subscription.end_date,
        )
    elif subscription.end_date > current_time:
        subscription.end_date = subscription.end_date + timedelta(days=total_days)
        logger.info(f"📅 Подписка активна, добавляем {total_days} дней ({days} + {bonus_days} бонус) к текущей дате окончания")
    else:
        subscription.end_date = current_time + timedelta(days=total_days)
        logger.info(f"📅 Подписка истекла, устанавливаем новую дату окончания на {total_days} дней ({days} + {bonus_days} бонус)")

    # УДАЛЕНО: Автоматическая конвертация триала по длительности
    # Теперь триал конвертируется ТОЛЬКО после успешного коммита продления
    # и ТОЛЬКО вызывающей функцией (например, _auto_extend_subscription)

    # Логируем статус подписки перед проверкой
    logger.info(f"🔄 Продление подписки {subscription.id}, текущий статус: {subscription.status}, дни: {days}")
    
    if days > 0 and subscription.status in (
        SubscriptionStatus.EXPIRED.value,
        SubscriptionStatus.DISABLED.value,
    ):
        previous_status = subscription.status
        subscription.status = SubscriptionStatus.ACTIVE.value
        logger.info(
            "🔄 Статус подписки %s изменён с %s на ACTIVE",
            subscription.id,
            previous_status,
        )
    elif days > 0 and subscription.status == SubscriptionStatus.PENDING.value:
        logger.warning(
            "⚠️ Попытка продлить PENDING подписку %s, дни: %s",
            subscription.id,
            days
        )

    if settings.RESET_TRAFFIC_ON_PAYMENT:
        subscription.traffic_used_gb = 0.0
        logger.info("🔄 Сбрасываем использованный трафик согласно настройке RESET_TRAFFIC_ON_PAYMENT")

    # Заглушка отказа в триале (create_trial_denied_subscription) создаётся без серверов.
    # Если её оплатили, без этого в панель уйдёт только платный сквад — пользователь
    # увидит одни VIP-хосты. Даём серверы, как при обычной покупке.
    if days > 0 and not subscription.is_trial and not subscription.connected_squads:
        from app.database.crud.server_squad import get_active_server_squads

        squads = await get_active_server_squads(db)
        subscription.connected_squads = [
            squad.squad_uuid for squad in squads if getattr(squad, "squad_uuid", None)
        ]
        logger.info(
            "🧩 Подписка %s без серверов — подключены активные сквады: %s",
            subscription.id,
            subscription.connected_squads,
        )

    # Оплаченная заглушка больше не заглушка: иначе teleVpn по флагу покажет «пробный истёк».
    if days > 0 and not subscription.is_trial and getattr(subscription, "used_trial_failed", False):
        subscription.used_trial_failed = False
        logger.info("🧩 Подписка %s оплачена — снят used_trial_failed", subscription.id)

    subscription.updated_at = current_time

    await db.commit()
    await db.refresh(subscription)
    await clear_notifications(db, subscription.id)

    logger.info(f"✅ Подписка продлена до: {subscription.end_date}")
    logger.info(f"📊 Новые параметры: статус={subscription.status}, окончание={subscription.end_date}")

    return subscription


async def add_subscription_traffic(
    db: AsyncSession,
    subscription: Subscription,
    gb: int
) -> Subscription:
    
    subscription.add_traffic(gb)
    subscription.updated_at = datetime.utcnow()
    
    await db.commit()
    await db.refresh(subscription)
    
    logger.info(f"📈 К подписке пользователя {subscription.user_id} добавлено {gb} ГБ трафика")
    return subscription


async def add_subscription_devices(
    db: AsyncSession,
    subscription: Subscription,
    devices: int
) -> Subscription:
    
    subscription.device_limit += devices
    subscription.updated_at = datetime.utcnow()
    
    await db.commit()
    await db.refresh(subscription)
    
    logger.info(f"📱 К подписке пользователя {subscription.user_id} добавлено {devices} устройств")
    return subscription


async def add_subscription_squad(
    db: AsyncSession,
    subscription: Subscription,
    squad_uuid: str
) -> Subscription:
    
    if squad_uuid not in subscription.connected_squads:
        subscription.connected_squads = subscription.connected_squads + [squad_uuid]
        subscription.updated_at = datetime.utcnow()
        
        await db.commit()
        await db.refresh(subscription)
        
        logger.info(f"🌍 К подписке пользователя {subscription.user_id} добавлен сквад {squad_uuid}")
    
    return subscription


async def remove_subscription_squad(
    db: AsyncSession,
    subscription: Subscription,
    squad_uuid: str
) -> Subscription:
    
    if squad_uuid in subscription.connected_squads:
        squads = subscription.connected_squads.copy()
        squads.remove(squad_uuid)
        subscription.connected_squads = squads
        subscription.updated_at = datetime.utcnow()
        
        await db.commit()
        await db.refresh(subscription)
        
        logger.info(f"🚫 Из подписки пользователя {subscription.user_id} удален сквад {squad_uuid}")
    
    return subscription


async def decrement_subscription_server_counts(
    db: AsyncSession,
    subscription: Optional[Subscription],
    *,
    subscription_servers: Optional[Iterable[SubscriptionServer]] = None,
) -> None:
    """Decrease server counters linked to the provided subscription."""

    if not subscription:
        return

    server_ids: set[int] = set()

    if subscription_servers is not None:
        for sub_server in subscription_servers:
            if sub_server and sub_server.server_squad_id is not None:
                server_ids.add(sub_server.server_squad_id)
    else:
        try:
            ids_from_links = await get_subscription_server_ids(db, subscription.id)
            server_ids.update(ids_from_links)
        except Exception as error:
            logger.error(
                "⚠️ Не удалось получить серверы подписки %s для уменьшения счетчика: %s",
                subscription.id,
                error,
            )

    connected_squads = list(subscription.connected_squads or [])
    if connected_squads:
        try:
            from app.database.crud.server_squad import get_server_ids_by_uuids

            squad_server_ids = await get_server_ids_by_uuids(db, connected_squads)
            server_ids.update(squad_server_ids)
        except Exception as error:
            logger.error(
                "⚠️ Не удалось сопоставить сквады подписки %s с серверами: %s",
                subscription.id,
                error,
            )

    if not server_ids:
        return

    try:
        from app.database.crud.server_squad import remove_user_from_servers

        await remove_user_from_servers(db, sorted(server_ids))
    except Exception as error:
        logger.error(
            "⚠️ Ошибка уменьшения счетчика пользователей серверов %s для подписки %s: %s",
            list(server_ids),
            subscription.id,
            error,
        )


async def update_subscription_autopay(
    db: AsyncSession,
    subscription: Subscription,
    enabled: bool,
    days_before: int = 3
) -> Subscription:
    
    subscription.autopay_enabled = enabled
    subscription.autopay_days_before = days_before
    subscription.updated_at = datetime.utcnow()
    
    await db.commit()
    await db.refresh(subscription)
    
    status = "включен" if enabled else "выключен"
    logger.info(f"💳 Автоплатеж для подписки пользователя {subscription.user_id} {status}")
    return subscription


async def deactivate_subscription(
    db: AsyncSession,
    subscription: Subscription
) -> Subscription:
    
    subscription.status = SubscriptionStatus.DISABLED.value
    subscription.updated_at = datetime.utcnow()
    
    await db.commit()
    await db.refresh(subscription)
    
    logger.info(f"❌ Подписка пользователя {subscription.user_id} деактивирована")
    return subscription


async def get_expiring_subscriptions(
    db: AsyncSession,
    days_before: int = 3
) -> List[Subscription]:
    
    threshold_date = datetime.utcnow() + timedelta(days=days_before)
    
    result = await db.execute(
        select(Subscription)
        .options(selectinload(Subscription.user))
        .where(
            and_(
                Subscription.status == SubscriptionStatus.ACTIVE.value,
                Subscription.end_date <= threshold_date,
                Subscription.end_date > datetime.utcnow()
            )
        )
    )
    return result.scalars().all()


async def get_expired_subscriptions(db: AsyncSession) -> List[Subscription]:
    
    result = await db.execute(
        select(Subscription)
        .options(selectinload(Subscription.user))
        .where(
            and_(
                Subscription.status == SubscriptionStatus.ACTIVE.value,
                Subscription.end_date <= datetime.utcnow()
            )
        )
    )
    return result.scalars().all()


async def get_subscriptions_for_autopay(db: AsyncSession) -> List[Subscription]:
    current_time = datetime.utcnow()
    
    result = await db.execute(
        select(Subscription)
        .options(selectinload(Subscription.user))
        .where(
            and_(
                Subscription.status == SubscriptionStatus.ACTIVE.value,
                Subscription.autopay_enabled == True,
                Subscription.is_trial == False 
            )
        )
    )
    all_autopay_subscriptions = result.scalars().all()
    
    ready_for_autopay = []
    for subscription in all_autopay_subscriptions:
        days_until_expiry = (subscription.end_date - current_time).days
        
        if days_until_expiry <= subscription.autopay_days_before and subscription.end_date > current_time:
            ready_for_autopay.append(subscription)
    
    return ready_for_autopay


async def get_subscriptions_statistics(db: AsyncSession) -> dict:
    
    total_result = await db.execute(select(func.count(Subscription.id)))
    total_subscriptions = total_result.scalar()
    
    active_result = await db.execute(
        select(func.count(Subscription.id))
        .where(Subscription.status == SubscriptionStatus.ACTIVE.value)
    )
    active_subscriptions = active_result.scalar()
    
    trial_result = await db.execute(
        select(func.count(Subscription.id))
        .where(
            and_(
                Subscription.is_trial == True,
                Subscription.status == SubscriptionStatus.ACTIVE.value
            )
        )
    )
    trial_subscriptions = trial_result.scalar()
    
    paid_subscriptions = active_subscriptions - trial_subscriptions
    
    today = datetime.utcnow().date()
    today_result = await db.execute(
        select(func.count(Subscription.id))
        .where(
            and_(
                Subscription.created_at >= today,
                Subscription.is_trial == False
            )
        )
    )
    purchased_today = today_result.scalar()
    
    week_ago = datetime.utcnow() - timedelta(days=7)
    week_result = await db.execute(
        select(func.count(Subscription.id))
        .where(
            and_(
                Subscription.created_at >= week_ago,
                Subscription.is_trial == False
            )
        )
    )
    purchased_week = week_result.scalar()
    
    month_ago = datetime.utcnow() - timedelta(days=30)
    month_result = await db.execute(
        select(func.count(Subscription.id))
        .where(
            and_(
                Subscription.created_at >= month_ago,
                Subscription.is_trial == False
            )
        )
    )
    purchased_month = month_result.scalar()
    
    try:
        from app.database.crud.subscription_conversion import get_conversion_statistics
        conversion_stats = await get_conversion_statistics(db)
        
        trial_to_paid_conversion = conversion_stats.get("conversion_rate", 0)
        renewals_count = conversion_stats.get("month_conversions", 0)
        
        logger.info(f"📊 Статистика конверсии из таблицы conversions:")
        logger.info(f"   Общее количество конверсий: {conversion_stats.get('total_conversions', 0)}")
        logger.info(f"   Процент конверсии: {trial_to_paid_conversion}%")
        logger.info(f"   Конверсий за месяц: {renewals_count}")
        
    except ImportError:
        logger.warning("⚠️ Таблица subscription_conversions не найдена, используем старую логику")
        
        users_with_paid_result = await db.execute(
            select(func.count(User.id))
            .where(User.has_had_paid_subscription == True)
        )
        users_with_paid = users_with_paid_result.scalar()
        
        total_users_result = await db.execute(select(func.count(User.id)))
        total_users = total_users_result.scalar()
        
        if total_users > 0:
            trial_to_paid_conversion = round((users_with_paid / total_users) * 100, 1)
        else:
            trial_to_paid_conversion = 0
            
        renewals_count = 0
    
    return {
        "total_subscriptions": total_subscriptions,
        "active_subscriptions": active_subscriptions,
        "trial_subscriptions": trial_subscriptions,
        "paid_subscriptions": paid_subscriptions,
        "purchased_today": purchased_today,
        "purchased_week": purchased_week,
        "purchased_month": purchased_month,
        "trial_to_paid_conversion": trial_to_paid_conversion,
        "renewals_count": renewals_count
    }


async def get_trial_statistics(db: AsyncSession) -> dict:
    now = datetime.utcnow()

    total_trials_result = await db.execute(
        select(func.count(Subscription.id)).where(Subscription.is_trial.is_(True))
    )
    total_trials = total_trials_result.scalar() or 0

    active_trials_result = await db.execute(
        select(func.count(Subscription.id)).where(
            Subscription.is_trial.is_(True),
            Subscription.end_date > now,
            Subscription.status.in_(
                [SubscriptionStatus.TRIAL.value, SubscriptionStatus.ACTIVE.value]
            ),
        )
    )
    active_trials = active_trials_result.scalar() or 0

    resettable_trials_result = await db.execute(
        select(func.count(Subscription.id))
        .join(User, Subscription.user_id == User.id)
        .where(
            Subscription.is_trial.is_(True),
            Subscription.end_date <= now,
            User.has_had_paid_subscription.is_(False),
        )
    )
    resettable_trials = resettable_trials_result.scalar() or 0

    return {
        "used_trials": total_trials,
        "active_trials": active_trials,
        "resettable_trials": resettable_trials,
    }


async def reset_trials_for_users_without_paid_subscription(db: AsyncSession) -> int:
    now = datetime.utcnow()

    result = await db.execute(
        select(Subscription)
        .options(
            selectinload(Subscription.user),
            selectinload(Subscription.subscription_servers),
        )
        .join(User, Subscription.user_id == User.id)
        .where(
            Subscription.is_trial.is_(True),
            Subscription.end_date <= now,
            User.has_had_paid_subscription.is_(False),
        )
    )

    subscriptions = result.scalars().unique().all()
    if not subscriptions:
        return 0

    reset_count = len(subscriptions)
    for subscription in subscriptions:
        try:
            await decrement_subscription_server_counts(
                db,
                subscription,
                subscription_servers=subscription.subscription_servers,
            )
        except Exception as error:  # pragma: no cover - defensive logging
            logger.error(
                "Не удалось обновить счётчики серверов при сбросе триала %s: %s",
                subscription.id,
                error,
            )

    subscription_ids = [subscription.id for subscription in subscriptions]

    if subscription_ids:
        try:
            await db.execute(
                delete(SubscriptionServer).where(
                    SubscriptionServer.subscription_id.in_(subscription_ids)
                )
            )
        except Exception as error:  # pragma: no cover - defensive logging
            logger.error(
                "Ошибка удаления серверных связей триалов %s: %s",
                subscription_ids,
                error,
            )
            raise

        await db.execute(delete(Subscription).where(Subscription.id.in_(subscription_ids)))

    try:
        await db.commit()
    except Exception as error:  # pragma: no cover - defensive logging
        await db.rollback()
        logger.error("Ошибка сохранения сброса триалов: %s", error)
        raise

    logger.info("♻️ Сброшено триальных подписок: %s", reset_count)
    return reset_count

async def update_subscription_usage(
    db: AsyncSession,
    subscription: Subscription,
    used_gb: float
) -> Subscription:
    subscription.traffic_used_gb = used_gb
    subscription.updated_at = datetime.utcnow()
    
    await db.commit()
    await db.refresh(subscription)
    
    return subscription

async def get_all_subscriptions(
    db: AsyncSession,
    page: int = 1,
    limit: int = 10
) -> Tuple[List[Subscription], int]:
    count_result = await db.execute(
        select(func.count(Subscription.id))
    )
    total_count = count_result.scalar()

    offset = (page - 1) * limit

    result = await db.execute(
        select(Subscription)
        .options(selectinload(Subscription.user))
        .order_by(Subscription.created_at.desc())
        .offset(offset)
        .limit(limit)
    )

    subscriptions = result.scalars().all()

    return subscriptions, total_count


async def get_subscriptions_batch(
    db: AsyncSession,
    offset: int = 0,
    limit: int = 500,
) -> List[Subscription]:
    """Получает подписки пачками для синхронизации. Загружает связанных пользователей."""
    result = await db.execute(
        select(Subscription)
        .options(selectinload(Subscription.user))
        .order_by(Subscription.id)
        .offset(offset)
        .limit(limit)
    )
    return list(result.scalars().all())

async def add_subscription_servers(
    db: AsyncSession,
    subscription: Subscription,
    server_squad_ids: List[int],
    paid_prices: List[int] = None
) -> Subscription:
    await db.refresh(subscription)
    
    if paid_prices is None:
        months_remaining = get_remaining_months(subscription.end_date)
        paid_prices = []
        
        from app.database.models import ServerSquad
        for server_id in server_squad_ids:
            result = await db.execute(
                select(ServerSquad.price_kopeks)
                .where(ServerSquad.id == server_id)
            )
            server_price_per_month = result.scalar() or 0
            total_price_for_period = server_price_per_month * months_remaining
            paid_prices.append(total_price_for_period)
    
    for i, server_id in enumerate(server_squad_ids):
        subscription_server = SubscriptionServer(
            subscription_id=subscription.id,  
            server_squad_id=server_id,
            paid_price_kopeks=paid_prices[i] if i < len(paid_prices) else 0
        )
        db.add(subscription_server)
    
    await db.commit()
    await db.refresh(subscription)
    
    logger.info(f"🌐 К подписке {subscription.id} добавлено {len(server_squad_ids)} серверов с ценами: {paid_prices}")
    return subscription

async def get_server_monthly_price(
    db: AsyncSession,
    server_squad_id: int
) -> int:
    from app.database.models import ServerSquad
    
    result = await db.execute(
        select(ServerSquad.price_kopeks)
        .where(ServerSquad.id == server_squad_id)
    )
    return result.scalar() or 0


async def get_servers_monthly_prices(
    db: AsyncSession,
    server_squad_ids: List[int]
) -> List[int]:
    prices = []
    for server_id in server_squad_ids:
        price = await get_server_monthly_price(db, server_id)
        prices.append(price)
    return prices

def _get_discount_percent(
    user: Optional[User],
    promo_group: Optional[PromoGroup],
    category: str,
    *,
    period_days: Optional[int] = None,
) -> int:
    if user is not None:
        try:
            return user.get_promo_discount(category, period_days)
        except AttributeError:
            pass

    if promo_group is not None:
        return promo_group.get_discount_percent(category, period_days)

    return 0


async def calculate_subscription_total_cost(
    db: AsyncSession,
    period_days: int,
    traffic_gb: int,
    server_squad_ids: List[int],
    devices: int,
    *,
    user: Optional[User] = None,
    promo_group: Optional[PromoGroup] = None,
) -> Tuple[int, dict]:
    from app.config import PERIOD_PRICES
    
    months_in_period = calculate_months_from_days(period_days)
    
    base_price_original = PERIOD_PRICES.get(period_days, 0)
    period_discount_percent = _get_discount_percent(
        user,
        promo_group,
        "period",
        period_days=period_days,
    )
    base_discount_total = base_price_original * period_discount_percent // 100
    base_price = base_price_original - base_discount_total
    
    promo_group = promo_group or (user.promo_group if user else None)

    traffic_price_per_month = settings.get_traffic_price(traffic_gb)
    traffic_discount_percent = _get_discount_percent(
        user,
        promo_group,
        "traffic",
        period_days=period_days,
    )
    traffic_discount_per_month = traffic_price_per_month * traffic_discount_percent // 100
    discounted_traffic_per_month = traffic_price_per_month - traffic_discount_per_month
    total_traffic_price = discounted_traffic_per_month * months_in_period
    total_traffic_discount = traffic_discount_per_month * months_in_period

    servers_prices = await get_servers_monthly_prices(db, server_squad_ids)
    servers_price_per_month = sum(servers_prices)
    servers_discount_percent = _get_discount_percent(
        user,
        promo_group,
        "servers",
        period_days=period_days,
    )
    servers_discount_per_month = servers_price_per_month * servers_discount_percent // 100
    discounted_servers_per_month = servers_price_per_month - servers_discount_per_month
    total_servers_price = discounted_servers_per_month * months_in_period
    total_servers_discount = servers_discount_per_month * months_in_period

    additional_devices = max(0, devices - settings.DEFAULT_DEVICE_LIMIT)
    # Calculate proportional price based on days: (price_per_month * period_days) / 30
    devices_price_total_original = int((additional_devices * settings.PRICE_PER_DEVICE * period_days) / 30)
    
    # We use this as "per month" base for discount calculation logic consistency, 
    # but effectively we want to apply discount to the total proportional amount.
    # To fit into existing structure where we sum up *_price_per_month * months_in_period:
    # We can set devices_price_per_month such that multiplied by months_in_period it equals our proportional total.
    
    if months_in_period > 0:
        devices_price_per_month = devices_price_total_original // months_in_period
    else:
        devices_price_per_month = devices_price_total_original
    
    devices_discount_percent = _get_discount_percent(
        user,
        promo_group,
        "devices",
        period_days=period_days,
    )
    
    # Calculate total discount based on the proportional total price
    total_devices_discount = devices_price_total_original * devices_discount_percent // 100
    total_devices_price = devices_price_total_original - total_devices_discount
    
    # For compatibility with details structure, we keep per_month values as theoretical monthly values
    devices_discount_per_month = devices_price_per_month * devices_discount_percent // 100
    discounted_devices_per_month = devices_price_per_month - devices_discount_per_month

    total_cost = base_price + total_traffic_price + total_servers_price + total_devices_price

    details = {
        'base_price': base_price,
        'base_price_original': base_price_original,
        'base_discount_percent': period_discount_percent,
        'base_discount_total': base_discount_total,
        'traffic_price_per_month': traffic_price_per_month,
        'traffic_discount_percent': traffic_discount_percent,
        'traffic_discount_total': total_traffic_discount,
        'total_traffic_price': total_traffic_price,
        'servers_price_per_month': servers_price_per_month,
        'servers_discount_percent': servers_discount_percent,
        'servers_discount_total': total_servers_discount,
        'total_servers_price': total_servers_price,
        'devices_price_per_month': devices_price_per_month,
        'devices_discount_percent': devices_discount_percent,
        'devices_discount_total': total_devices_discount,
        'total_devices_price': total_devices_price,
        'months_in_period': months_in_period,
        'servers_individual_prices': [
            (price - (price * servers_discount_percent // 100)) * months_in_period
            for price in servers_prices
        ]
    }

    logger.debug(f"📊 Расчет стоимости подписки на {period_days} дней ({months_in_period} мес):")
    logger.debug(f"   Базовый период: {base_price/100}₽")
    if total_traffic_price > 0:
        message = (
            f"   Трафик: {traffic_price_per_month/100}₽/мес × {months_in_period} = {total_traffic_price/100}₽"
        )
        if total_traffic_discount > 0:
            message += (
                f" (скидка {traffic_discount_percent}%: -{total_traffic_discount/100}₽)"
            )
        logger.debug(message)
    if total_servers_price > 0:
        message = (
            f"   Серверы: {servers_price_per_month/100}₽/мес × {months_in_period} = {total_servers_price/100}₽"
        )
        if total_servers_discount > 0:
            message += (
                f" (скидка {servers_discount_percent}%: -{total_servers_discount/100}₽)"
            )
        logger.debug(message)
    if total_devices_price > 0:
        message = (
            f"   Устройства: {devices_price_per_month/100}₽/мес × {months_in_period} = {total_devices_price/100}₽"
        )
        if total_devices_discount > 0:
            message += (
                f" (скидка {devices_discount_percent}%: -{total_devices_discount/100}₽)"
            )
        logger.debug(message)
    logger.debug(f"   ИТОГО: {total_cost/100}₽")
    
    return total_cost, details
    
async def get_subscription_server_ids(
    db: AsyncSession,
    subscription_id: int
) -> List[int]:
    
    result = await db.execute(
        select(SubscriptionServer.server_squad_id)
        .where(SubscriptionServer.subscription_id == subscription_id)
    )
    return [row[0] for row in result.fetchall()]


async def get_subscription_servers(
    db: AsyncSession,
    subscription_id: int
) -> List[dict]:
    
    from app.database.models import ServerSquad
    
    result = await db.execute(
        select(SubscriptionServer, ServerSquad)
        .join(ServerSquad, SubscriptionServer.server_squad_id == ServerSquad.id)
        .where(SubscriptionServer.subscription_id == subscription_id)
    )
    
    servers_info = []
    for sub_server, server_squad in result.fetchall():
        servers_info.append({
            'server_id': server_squad.id,
            'squad_uuid': server_squad.squad_uuid,
            'display_name': server_squad.display_name,
            'country_code': server_squad.country_code,
            'paid_price_kopeks': sub_server.paid_price_kopeks,
            'connected_at': sub_server.connected_at,
            'is_available': server_squad.is_available
        })
    
    return servers_info

async def remove_subscription_servers(
    db: AsyncSession,
    subscription_id: int,
    server_squad_ids: List[int]
) -> bool:
    try:
        from app.database.models import SubscriptionServer
        from sqlalchemy import delete
        
        await db.execute(
            delete(SubscriptionServer)
            .where(
                SubscriptionServer.subscription_id == subscription_id,
                SubscriptionServer.server_squad_id.in_(server_squad_ids)
            )
        )
        
        await db.commit()
        logger.info(f"🗑️ Удалены серверы {server_squad_ids} из подписки {subscription_id}")
        return True
        
    except Exception as e:
        logger.error(f"Ошибка удаления серверов из подписки: {e}")
        await db.rollback()
        return False


async def get_subscription_renewal_cost(
    db: AsyncSession,
    subscription_id: int,
    period_days: int,
    *,
    user: Optional[User] = None,
    promo_group: Optional[PromoGroup] = None,
) -> int:
    try:
        from app.config import PERIOD_PRICES

        months_in_period = calculate_months_from_days(period_days)

        base_price = PERIOD_PRICES.get(period_days, 0)

        result = await db.execute(
            select(Subscription)
            .options(
                selectinload(Subscription.user).selectinload(User.user_promo_groups).selectinload(UserPromoGroup.promo_group),
            )
            .where(Subscription.id == subscription_id)
        )
        subscription = result.scalar_one_or_none()
        if not subscription:
            return base_price

        if user is None:
            user = subscription.user
        promo_group = promo_group or (user.promo_group if user else None)

        servers_info = await get_subscription_servers(db, subscription_id)
        servers_price_per_month = 0
        for server_info in servers_info:
            from app.database.models import ServerSquad
            result = await db.execute(
                select(ServerSquad.price_kopeks)
                .where(ServerSquad.id == server_info['server_id'])
            )
            current_server_price = result.scalar() or 0
            servers_price_per_month += current_server_price

        servers_discount_percent = _get_discount_percent(
            user,
            promo_group,
            "servers",
            period_days=period_days,
        )
        servers_discount_per_month = servers_price_per_month * servers_discount_percent // 100
        discounted_servers_per_month = servers_price_per_month - servers_discount_per_month
        total_servers_cost = discounted_servers_per_month * months_in_period
        total_servers_discount = servers_discount_per_month * months_in_period

        traffic_price_per_month = settings.get_traffic_price(subscription.traffic_limit_gb)
        traffic_discount_percent = _get_discount_percent(
            user,
            promo_group,
            "traffic",
            period_days=period_days,
        )
        traffic_discount_per_month = traffic_price_per_month * traffic_discount_percent // 100
        discounted_traffic_per_month = traffic_price_per_month - traffic_discount_per_month
        total_traffic_cost = discounted_traffic_per_month * months_in_period
        total_traffic_discount = traffic_discount_per_month * months_in_period

        additional_devices = max(0, subscription.device_limit - settings.DEFAULT_DEVICE_LIMIT)
        devices_price_per_month = additional_devices * settings.PRICE_PER_DEVICE
        devices_discount_percent = _get_discount_percent(
            user,
            promo_group,
            "devices",
            period_days=period_days,
        )
        devices_discount_per_month = devices_price_per_month * devices_discount_percent // 100
        discounted_devices_per_month = devices_price_per_month - devices_discount_per_month
        total_devices_cost = discounted_devices_per_month * months_in_period
        total_devices_discount = devices_discount_per_month * months_in_period

        total_cost = base_price + total_servers_cost + total_traffic_cost + total_devices_cost

        logger.info(f"💰 Расчет продления подписки {subscription_id} на {period_days} дней ({months_in_period} мес):")
        logger.info(f"   📅 Период: {base_price/100}₽")
        if total_servers_cost > 0:
            message = (
                f"   🌍 Серверы: {servers_price_per_month/100}₽/мес × {months_in_period} = {total_servers_cost/100}₽"
            )
            if total_servers_discount > 0:
                message += (
                    f" (скидка {servers_discount_percent}%: -{total_servers_discount/100}₽)"
                )
            logger.info(message)
        if total_traffic_cost > 0:
            message = (
                f"   📊 Трафик: {traffic_price_per_month/100}₽/мес × {months_in_period} = {total_traffic_cost/100}₽"
            )
            if total_traffic_discount > 0:
                message += (
                    f" (скидка {traffic_discount_percent}%: -{total_traffic_discount/100}₽)"
                )
            logger.info(message)
        if total_devices_cost > 0:
            message = (
                f"   📱 Устройства: {devices_price_per_month/100}₽/мес × {months_in_period} = {total_devices_cost/100}₽"
            )
            if total_devices_discount > 0:
                message += (
                    f" (скидка {devices_discount_percent}%: -{total_devices_discount/100}₽)"
                )
            logger.info(message)
        logger.info(f"   💎 ИТОГО: {total_cost/100}₽")
        
        return total_cost
        
    except Exception as e:
        logger.error(f"Ошибка расчета стоимости продления: {e}")
        from app.config import PERIOD_PRICES
        return PERIOD_PRICES.get(period_days, 0)

async def calculate_addon_cost_for_remaining_period(
    db: AsyncSession,
    subscription: Subscription,
    additional_traffic_gb: int = 0,
    additional_devices: int = 0,
    additional_server_ids: List[int] = None,
    *,
    user: Optional[User] = None,
    promo_group: Optional[PromoGroup] = None,
) -> int:
    if additional_server_ids is None:
        additional_server_ids = []

    months_to_pay = get_remaining_months(subscription.end_date)
    period_hint_days = months_to_pay * 30 if months_to_pay > 0 else None

    total_cost = 0

    if user is None:
        user = getattr(subscription, "user", None)
    promo_group = promo_group or (user.promo_group if user else None)

    if additional_traffic_gb > 0:
        traffic_price_per_month = settings.get_traffic_price(additional_traffic_gb)
        traffic_discount_percent = _get_discount_percent(
            user,
            promo_group,
            "traffic",
            period_days=period_hint_days,
        )
        traffic_discount_per_month = traffic_price_per_month * traffic_discount_percent // 100
        discounted_traffic_per_month = traffic_price_per_month - traffic_discount_per_month
        traffic_total_cost = discounted_traffic_per_month * months_to_pay
        total_cost += traffic_total_cost
        message = (
            f"Трафик +{additional_traffic_gb}ГБ: {traffic_price_per_month/100}₽/мес × {months_to_pay} = {traffic_total_cost/100}₽"
        )
        if traffic_discount_per_month > 0:
            message += (
                f" (скидка {traffic_discount_percent}%: -{traffic_discount_per_month * months_to_pay/100}₽)"
            )
        logger.info(message)

    if additional_devices > 0:
        # Calculate remaining days for proportional pricing
        current_time = datetime.utcnow()
        remaining_days = max(1, (subscription.end_date - current_time).days)
        
        devices_price_per_month = additional_devices * settings.PRICE_PER_DEVICE
        
        # Proportional total price: (monthly_price * remaining_days) / 30
        devices_total_price_original = int((devices_price_per_month * remaining_days) / 30)
        
        devices_discount_percent = _get_discount_percent(
            user,
            promo_group,
            "devices",
            period_days=period_hint_days,
        )
        
        devices_discount_total = devices_total_price_original * devices_discount_percent // 100
        devices_total_cost = devices_total_price_original - devices_discount_total
        
        total_cost += devices_total_cost
        
        # For logging/display purposes we still show monthly rate
        devices_discount_per_month = devices_price_per_month * devices_discount_percent // 100
        
        message = (
            f"Устройства +{additional_devices}: {devices_price_per_month/100}₽/мес × {remaining_days} дн. = {devices_total_cost/100}₽"
        )
        if devices_discount_total > 0:
            message += (
                f" (скидка {devices_discount_percent}%: -{devices_discount_total/100}₽)"
            )
        logger.info(message)

    if additional_server_ids:
        from app.database.models import ServerSquad
        for server_id in additional_server_ids:
            result = await db.execute(
                select(ServerSquad.price_kopeks, ServerSquad.display_name)
                .where(ServerSquad.id == server_id)
            )
            server_data = result.first()
            if server_data:
                server_price_per_month, server_name = server_data
                servers_discount_percent = _get_discount_percent(
                    user,
                    promo_group,
                    "servers",
                    period_days=period_hint_days,
                )
                server_discount_per_month = server_price_per_month * servers_discount_percent // 100
                discounted_server_per_month = server_price_per_month - server_discount_per_month
                server_total_cost = discounted_server_per_month * months_to_pay
                total_cost += server_total_cost
                message = (
                    f"Сервер {server_name}: {server_price_per_month/100}₽/мес × {months_to_pay} = {server_total_cost/100}₽"
                )
                if server_discount_per_month > 0:
                    message += (
                        f" (скидка {servers_discount_percent}%: -{server_discount_per_month * months_to_pay/100}₽)"
                    )
                logger.info(message)
    
    logger.info(f"💰 Итого доплата за {months_to_pay} мес: {total_cost/100}₽")
    return total_cost

async def expire_subscription(
    db: AsyncSession,
    subscription: Subscription
) -> Subscription:
    
    subscription.status = SubscriptionStatus.EXPIRED.value
    subscription.updated_at = datetime.utcnow()
    
    await db.commit()
    await db.refresh(subscription)
    
    logger.info(f"⏰ Подписка пользователя {subscription.user_id} помечена как истёкшая")
    return subscription


async def check_and_update_subscription_status(
    db: AsyncSession,
    subscription: Subscription
) -> Subscription:
    
    current_time = datetime.utcnow()
    
    logger.info(
        "🔍 Проверка статуса подписки %s, текущий статус: %s, дата окончания: %s, текущее время: %s",
        subscription.id,
        subscription.status,
        format_local_datetime(subscription.end_date),
        format_local_datetime(current_time),
    )
    
    if (subscription.status == SubscriptionStatus.ACTIVE.value and 
        subscription.end_date <= current_time):
        
        subscription.status = SubscriptionStatus.EXPIRED.value
        subscription.updated_at = current_time
        
        await db.commit()
        await db.refresh(subscription)
        
        logger.info(f"⏰ Статус подписки пользователя {subscription.user_id} изменен на 'expired'")
    elif subscription.status == SubscriptionStatus.PENDING.value:
        logger.info(f"ℹ️ Проверка PENDING подписки {subscription.id}, статус остается без изменений")
    
    return subscription

async def create_subscription_no_commit(
    db: AsyncSession,
    user_id: int,
    status: str = "trial",
    is_trial: bool = True,
    end_date: datetime = None,
    traffic_limit_gb: int = 10,
    traffic_used_gb: float = 0.0,
    device_limit: int = 1,
    connected_squads: list = None,
    remnawave_short_uuid: str = None,
    subscription_url: str = "",
    subscription_crypto_link: str = "",
    autopay_enabled: Optional[bool] = None,
    autopay_days_before: Optional[int] = None,
) -> Subscription:
    """
    Создает подписку без немедленного коммита для пакетной обработки
    """
    
    if end_date is None:
        end_date = datetime.utcnow() + timedelta(days=3)
    
    if connected_squads is None:
        connected_squads = []
    
    subscription = Subscription(
        user_id=user_id,
        status=status,
        is_trial=is_trial,
        end_date=end_date,
        traffic_limit_gb=traffic_limit_gb,
        traffic_used_gb=traffic_used_gb,
        device_limit=device_limit,
        connected_squads=connected_squads,
        remnawave_short_uuid=remnawave_short_uuid,
        subscription_url=subscription_url,
        subscription_crypto_link=subscription_crypto_link,
        autopay_enabled=(
            settings.is_autopay_enabled_by_default()
            if autopay_enabled is None
            else autopay_enabled
        ),
        autopay_days_before=(
            settings.DEFAULT_AUTOPAY_DAYS_BEFORE
            if autopay_days_before is None
            else autopay_days_before
        ),
    )
    
    db.add(subscription)
    # Не коммитим сразу, оставляем для пакетной обработки
    
    logger.info(f"✅ Подготовлена подписка для пользователя {user_id} (ожидает коммита)")
    return subscription


async def create_subscription(
    db: AsyncSession,
    user_id: int,
    status: str = "trial",
    is_trial: bool = True,
    end_date: datetime = None,
    traffic_limit_gb: int = 10,
    traffic_used_gb: float = 0.0,
    device_limit: int = 1,
    connected_squads: list = None,
    remnawave_short_uuid: str = None,
    subscription_url: str = "",
    subscription_crypto_link: str = "",
    autopay_enabled: Optional[bool] = None,
    autopay_days_before: Optional[int] = None,
) -> Subscription:
    
    if end_date is None:
        end_date = datetime.utcnow() + timedelta(days=3)
    
    if connected_squads is None:
        connected_squads = []
    
    subscription = Subscription(
        user_id=user_id,
        status=status,
        is_trial=is_trial,
        end_date=end_date,
        traffic_limit_gb=traffic_limit_gb,
        traffic_used_gb=traffic_used_gb,
        device_limit=device_limit,
        connected_squads=connected_squads,
        remnawave_short_uuid=remnawave_short_uuid,
        subscription_url=subscription_url,
        subscription_crypto_link=subscription_crypto_link,
        autopay_enabled=(
            settings.is_autopay_enabled_by_default()
            if autopay_enabled is None
            else autopay_enabled
        ),
        autopay_days_before=(
            settings.DEFAULT_AUTOPAY_DAYS_BEFORE
            if autopay_days_before is None
            else autopay_days_before
        ),
    )
    
    db.add(subscription)
    await db.commit()
    await db.refresh(subscription)
    
    logger.info(f"✅ Создана подписка для пользователя {user_id}")
    return subscription


async def create_pending_subscription(
    db: AsyncSession,
    user_id: int,
    duration_days: int,
    traffic_limit_gb: int = 0,
    device_limit: int = 1,
    connected_squads: List[str] = None,
    payment_method: str = "pending",
    total_price_kopeks: int = 0
) -> Subscription:
    """Creates a pending subscription that will be activated after payment."""
    
    current_time = datetime.utcnow()
    end_date = current_time + timedelta(days=duration_days)

    existing_subscription = await get_subscription_by_user_id(db, user_id)

    if existing_subscription:
        if (
            existing_subscription.status == SubscriptionStatus.ACTIVE.value
            and existing_subscription.end_date > current_time
            and not existing_subscription.is_trial
        ):
            logger.warning(
                "⚠️ Попытка создать pending подписку для активного пользователя %s. Возвращаем существующую запись.",
                user_id,
            )
            return existing_subscription

        existing_subscription.status = SubscriptionStatus.PENDING.value
        existing_subscription.is_trial = False
        existing_subscription.start_date = current_time
        existing_subscription.end_date = end_date
        existing_subscription.traffic_limit_gb = traffic_limit_gb
        existing_subscription.device_limit = device_limit
        existing_subscription.connected_squads = connected_squads or []
        existing_subscription.traffic_used_gb = 0.0
        existing_subscription.updated_at = current_time

        await db.commit()
        await db.refresh(existing_subscription)

        logger.info(
            "♻️ Обновлена ожидающая подписка пользователя %s, ID: %s, метод оплаты: %s",
            user_id,
            existing_subscription.id,
            payment_method,
        )
        return existing_subscription

    subscription = Subscription(
        user_id=user_id,
        status=SubscriptionStatus.PENDING.value,
        is_trial=False,
        start_date=current_time,
        end_date=end_date,
        traffic_limit_gb=traffic_limit_gb,
        device_limit=device_limit,
        connected_squads=connected_squads or [],
        autopay_enabled=settings.is_autopay_enabled_by_default(),
        autopay_days_before=settings.DEFAULT_AUTOPAY_DAYS_BEFORE,
    )
    
    db.add(subscription)
    await db.commit()
    await db.refresh(subscription)
    
    logger.info(
        "💳 Создана ожидающая подписка для пользователя %s, ID: %s, метод оплаты: %s",
        user_id,
        subscription.id,
        payment_method,
    )
    
    return subscription


async def activate_pending_subscription(
    db: AsyncSession,
    user_id: int,
    period_days: int = None
) -> Optional[Subscription]:
    """Активирует pending подписку пользователя, меняя её статус на ACTIVE."""
    from sqlalchemy import and_
    
    logger.info(f"Активация pending подписки: пользователь {user_id}, период {period_days} дней")
    
    # Находим pending подписку пользователя
    result = await db.execute(
        select(Subscription)
        .where(
            and_(
                Subscription.user_id == user_id,
                Subscription.status == SubscriptionStatus.PENDING.value
            )
        )
    )
    pending_subscription = result.scalar_one_or_none()
    
    if not pending_subscription:
        logger.warning(f"Не найдена pending подписка для пользователя {user_id}")
        return None
    
    logger.info(f"Найдена pending подписка {pending_subscription.id} для пользователя {user_id}, статус: {pending_subscription.status}")
    
    # Обновляем статус подписки на ACTIVE
    current_time = datetime.utcnow()
    pending_subscription.status = SubscriptionStatus.ACTIVE.value
    
    # Если указан период, обновляем дату окончания
    if period_days is not None:
        effective_start = pending_subscription.start_date or current_time
        if effective_start < current_time:
            effective_start = current_time
        pending_subscription.end_date = effective_start + timedelta(days=period_days)
    
    # Обновляем дату начала, если она не установлена или в прошлом
    if not pending_subscription.start_date or pending_subscription.start_date < current_time:
        pending_subscription.start_date = current_time
    
    await db.commit()
    await db.refresh(pending_subscription)
    
    logger.info(f"Подписка пользователя {user_id} активирована, ID: {pending_subscription.id}")
    
    return pending_subscription
