import logging
import secrets
import string
from datetime import datetime, timedelta
from typing import Optional, List, Dict
from sqlalchemy import select, and_, or_, func, case, nullslast, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload, joinedload
from sqlalchemy.exc import IntegrityError

from app.database.models import (
    User,
    UserStatus,
    Subscription,
    SubscriptionStatus,
    Transaction,
    PromoGroup,
    UserPromoGroup,
    PaymentMethod,
    TransactionType,
)
from app.config import settings
from app.database.crud.promo_group import get_default_promo_group
from app.database.crud.discount_offer import get_latest_claimed_offer_for_user
from app.database.crud.promo_offer_log import log_promo_offer_action
from app.utils.signup_attribution import acquisition_source_from
from app.utils.validators import sanitize_telegram_name

logger = logging.getLogger(__name__)


def generate_referral_code() -> str:
    alphabet = string.ascii_letters + string.digits
    code_suffix = ''.join(secrets.choice(alphabet) for _ in range(8))
    return f"ref{code_suffix}"


async def get_user_by_id(db: AsyncSession, user_id: int) -> Optional[User]:
    result = await db.execute(
        select(User)
        .options(
            selectinload(User.subscription),
            selectinload(User.user_promo_groups).selectinload(UserPromoGroup.promo_group),
            selectinload(User.referrer),
            selectinload(User.promo_group),
        )
        .where(User.id == user_id)
    )
    user = result.scalar_one_or_none()
    
    if user and user.subscription:
        # Загружаем дополнительные зависимости для subscription
        _ = user.subscription.is_active
    
    return user


def _scope_for(bot_id: Optional[int]) -> Optional[int]:
    from app.branding.context import current_bot_id
    from app.utils.bot_registry import account_scope_for_bot

    return account_scope_for_bot(bot_id if bot_id is not None else current_bot_id())


def telegram_account_clause(telegram_id: int, bot_id: Optional[int] = None):
    """Аккаунты telegram_id, видимые из бота: старый общий или аккаунт скоупа бота.

    bot_id по умолчанию — бот текущего апдейта; вне апдейта — основной. В боте
    владельца общий аккаунт виден, только если в этом боте и заведён.
    """
    from app.branding.context import current_bot_id
    from app.utils.bot_registry import has_isolated_accounts

    bot = bot_id if bot_id is not None else current_bot_id()
    scope = _scope_for(bot_id)
    if has_isolated_accounts(bot):
        own_legacy = and_(User.account_scope_bot_id.is_(None), User.bot_id == bot)
        return and_(User.telegram_id == telegram_id, or_(User.account_scope_bot_id == scope, own_legacy))
    scope_condition = User.account_scope_bot_id.is_(None)
    if scope is not None:
        scope_condition = or_(scope_condition, User.account_scope_bot_id == scope)
    return and_(User.telegram_id == telegram_id, scope_condition)


async def get_user_by_telegram_id(
    db: AsyncSession,
    telegram_id: int,
    *,
    bot_id: Optional[int] = None,
) -> Optional[User]:
    """Аккаунт пользователя Telegram в боте `bot_id` (по умолчанию — бот апдейта).

    Старый общий аккаунт (заведён до разделения) находится в любом боте и
    имеет приоритет; новые пользователи получают отдельный аккаунт на скоуп.
    """
    result = await db.execute(
        select(User)
        .options(
            selectinload(User.subscription),
            selectinload(User.user_promo_groups).selectinload(UserPromoGroup.promo_group),
            selectinload(User.referrer),
            selectinload(User.promo_group),
        )
        .where(telegram_account_clause(telegram_id, bot_id))
        .order_by(User.account_scope_bot_id.is_not(None), User.id)
        .limit(1)
    )
    user = result.scalars().first()

    if user and user.subscription:
        # Загружаем дополнительные зависимости для subscription
        _ = user.subscription.is_active

    return user


async def get_users_by_telegram_id(db: AsyncSession, telegram_id: int) -> List[User]:
    """Все аккаунты telegram_id во всех ботах (для админских операций над человеком)."""
    result = await db.execute(
        select(User)
        .where(User.telegram_id == telegram_id)
        .order_by(User.id)
    )
    return list(result.scalars().all())


async def get_user_by_username(db: AsyncSession, username: str) -> Optional[User]:
    if not username:
        return None

    normalized = username.lower()

    result = await db.execute(
        select(User)
        .options(
            selectinload(User.subscription),
            selectinload(User.user_promo_groups).selectinload(UserPromoGroup.promo_group),
            selectinload(User.referrer),
            selectinload(User.promo_group),
        )
        .where(func.lower(User.username) == normalized)
    )

    user = result.scalar_one_or_none()

    if user and user.subscription:
        # Загружаем дополнительные зависимости для subscription
        _ = user.subscription.is_active

    return user


async def get_user_by_email(db: AsyncSession, email: str) -> Optional[User]:
    if not email:
        return None

    normalized = email.strip().lower()

    result = await db.execute(
        select(User)
        .options(
            selectinload(User.subscription),
            selectinload(User.user_promo_groups).selectinload(UserPromoGroup.promo_group),
            selectinload(User.referrer),
            selectinload(User.promo_group),
        )
        .where(func.lower(User.email) == normalized)
    )

    user = result.scalar_one_or_none()

    if user and user.subscription:
        _ = user.subscription.is_active

    return user


async def get_user_by_referral_code(db: AsyncSession, referral_code: str) -> Optional[User]:
    result = await db.execute(
        select(User)
        .options(
            selectinload(User.subscription),
            selectinload(User.promo_group),
            selectinload(User.referrer),
        )
        .where(User.referral_code == referral_code)
    )
    user = result.scalar_one_or_none()
    
    if user and user.subscription:
        # Загружаем дополнительные зависимости для subscription
        _ = user.subscription.is_active
    
    return user


async def resolve_referrer_by_link_payload(
    db: AsyncSession, payload: str
) -> Optional[User]:
    referrer = await get_user_by_referral_code(db, payload)
    if referrer:
        return referrer

    if payload.startswith("ref_"):
        raw_id = payload[4:]
        if raw_id.isdigit():
            legacy_referrer = await get_user_by_telegram_id(db, int(raw_id))
            if legacy_referrer:
                logger.info(
                    "🔁 Старая реф-ссылка: %s → user telegram_id=%s",
                    payload,
                    raw_id,
                )
                return legacy_referrer

    return None


async def get_user_by_remnawave_uuid(db: AsyncSession, remnawave_uuid: str) -> Optional[User]:
    result = await db.execute(
        select(User)
        .options(
            selectinload(User.subscription),
            selectinload(User.promo_group),
            selectinload(User.referrer),
        )
        .where(User.remnawave_uuid == remnawave_uuid)
    )
    user = result.scalar_one_or_none()

    if user and user.subscription:
        # Загружаем дополнительные зависимости для subscription
        _ = user.subscription.is_active

    return user


async def get_user_by_support_account_id(
    db: AsyncSession, account_id: str
) -> Optional[User]:
    """Resolve the stable account id exposed by ``/cabinet/me``.

    Depending on the user's history that id is a Remnawave subscription short
    UUID, a Remnawave user UUID, or the ``user-<internal id>`` fallback.
    """
    normalized = (account_id or "").strip()
    if not normalized:
        return None

    if normalized.startswith("user-") and normalized[5:].isdigit():
        return await get_user_by_id(db, int(normalized[5:]))

    result = await db.execute(
        select(User)
        .outerjoin(Subscription, Subscription.user_id == User.id)
        .options(
            selectinload(User.subscription),
            selectinload(User.user_promo_groups).selectinload(UserPromoGroup.promo_group),
            selectinload(User.referrer),
            selectinload(User.promo_group),
        )
        .where(
            or_(
                User.remnawave_uuid == normalized,
                Subscription.remnawave_short_uuid == normalized,
            )
        )
        .order_by(Subscription.created_at.desc().nullslast())
        .limit(1)
    )
    user = result.scalar_one_or_none()
    if user and user.subscription:
        _ = user.subscription.is_active
    return user


async def create_unique_referral_code(db: AsyncSession) -> str:
    max_attempts = 10
    
    for _ in range(max_attempts):
        code = generate_referral_code()
        existing_user = await get_user_by_referral_code(db, code)
        if not existing_user:
            return code
    
    timestamp = str(int(datetime.utcnow().timestamp()))[-6:]
    return f"ref{timestamp}"


async def _sync_users_sequence(db: AsyncSession) -> None:
    """Ensure the users.id sequence matches the current max ID."""
    await db.execute(
        text(
            "SELECT setval('users_id_seq', "
            "COALESCE((SELECT MAX(id) FROM users), 0) + 1, false)"
        )
    )
    await db.commit()
    logger.warning(
        "🔄 Последовательность users_id_seq была синхронизирована с текущим максимумом id"
    )


async def _get_or_create_default_promo_group(db: AsyncSession) -> PromoGroup:
    default_group = await get_default_promo_group(db)
    if default_group:
        return default_group

    default_group = PromoGroup(
        name="Базовый юзер",
        server_discount_percent=0,
        traffic_discount_percent=0,
        device_discount_percent=0,
        is_default=True,
    )
    db.add(default_group)
    await db.flush()
    return default_group


async def create_user_no_commit(
    db: AsyncSession,
    telegram_id: int,
    username: str = None,
    first_name: str = None,
    last_name: str = None,
    language: str = "ru",
    language_code: str = None,
    referred_by_id: int = None,
    referral_code: str = None,
    bot_id: int = None,
) -> User:
    """
    Создает пользователя без немедленного коммита для пакетной обработки
    """
    
    if not referral_code:
        referral_code = await create_unique_referral_code(db)
    
    default_group = await _get_or_create_default_promo_group(db)
    promo_group_id = default_group.id

    safe_first = sanitize_telegram_name(first_name)
    safe_last = sanitize_telegram_name(last_name)
    user = User(
        telegram_id=telegram_id,
        username=username,
        first_name=safe_first,
        last_name=safe_last,
        language=language,
        language_code=language_code,
        referred_by_id=referred_by_id,
        referral_code=referral_code,
        balance_kopeks=0,
        has_had_paid_subscription=False,
        has_made_first_topup=False,
        promo_group_id=promo_group_id,
        bot_id=bot_id,
        account_scope_bot_id=_scope_for(bot_id),
    )

    db.add(user)

    # Обязательно выполняем flush, чтобы получить присвоенный первичный ключ
    await db.flush()

    # Сохраняем ссылку на группу, чтобы дальнейшие операции могли её использовать
    user.promo_group = default_group

    # Не коммитим сразу, оставляем для пакетной обработки
    logger.info(
        f"✅ Подготовлен пользователь {telegram_id} с реферальным кодом {referral_code} (ожидает коммита)"
    )
    return user


async def create_user(
    db: AsyncSession,
    telegram_id: int,
    username: str = None,
    first_name: str = None,
    last_name: str = None,
    language: str = "ru",
    language_code: str = None,
    referred_by_id: int = None,
    referral_code: str = None,
    bot_id: int = None,
) -> User:
    
    if not referral_code:
        referral_code = await create_unique_referral_code(db)
    
    attempts = 3

    for attempt in range(1, attempts + 1):
        default_group = await _get_or_create_default_promo_group(db)
        promo_group_id = default_group.id

        safe_first = sanitize_telegram_name(first_name)
        safe_last = sanitize_telegram_name(last_name)
        user = User(
            telegram_id=telegram_id,
            username=username,
            first_name=safe_first,
            last_name=safe_last,
            language=language,
            language_code=language_code,
            referred_by_id=referred_by_id,
            referral_code=referral_code,
            balance_kopeks=0,
            has_had_paid_subscription=False,
            has_made_first_topup=False,
            promo_group_id=promo_group_id,
            bot_id=bot_id,
            account_scope_bot_id=_scope_for(bot_id),
        )

        db.add(user)

        try:
            await db.commit()
            await db.refresh(user)

            user.promo_group = default_group
            logger.info(
                f"✅ Создан пользователь {telegram_id} с реферальным кодом {referral_code}"
            )
            return user

        except IntegrityError as exc:
            await db.rollback()

            if (
                isinstance(getattr(exc, "orig", None), Exception)
                and "users_pkey" in str(exc.orig)
                and attempt < attempts
            ):
                logger.warning(
                    "⚠️ Обнаружено несоответствие последовательности users_id_seq при создании пользователя %s. "
                    "Выполняем повторную синхронизацию (попытка %s/%s)",
                    telegram_id,
                    attempt,
                    attempts,
                )
                await _sync_users_sequence(db)
                continue

            raise

    raise RuntimeError("Не удалось создать пользователя после синхронизации последовательности")


async def create_web_user(
    db: AsyncSession,
    email: Optional[str],
    password_hash: Optional[str],
    language: str = "ru",
    referred_by_id: int = None,
    referral_code: str = None,
    first_name: str = None,
    auth_source: str = "web",
    signup_attribution: Optional[Dict[str, str]] = None,
) -> User:
    """
    Создаёт пользователя без Telegram (email + пароль).
    telegram_id остаётся NULL. auth_source фиксирует источник регистрации:
    "web" — личный кабинет, "app" — мобильное приложение teleVpn (OTP-флоу).
    """

    if not referral_code:
        referral_code = await create_unique_referral_code(db)

    # Без email: вход через внешний аккаунт (VK ID без почты, MAX).
    normalized_email = email.strip().lower() if email else None

    default_group = await _get_or_create_default_promo_group(db)
    promo_group_id = default_group.id

    user = User(
        telegram_id=None,
        email=normalized_email,
        password_hash=password_hash,
        auth_source=auth_source,
        email_verified=False,
        first_name=sanitize_telegram_name(first_name),
        language=language,
        referred_by_id=referred_by_id,
        referral_code=referral_code,
        balance_kopeks=0,
        has_had_paid_subscription=False,
        has_made_first_topup=False,
        promo_group_id=promo_group_id,
        signup_attribution=signup_attribution or None,
        acquisition_source=acquisition_source_from(signup_attribution),
    )

    db.add(user)
    await db.commit()
    await db.refresh(user)

    user.promo_group = default_group
    logger.info(
        f"✅ Создан пользователь {normalized_email or user.id} (источник: {auth_source}) "
        f"с реферальным кодом {referral_code}"
        + (f", метки: {signup_attribution}" if signup_attribution else "")
    )
    return user


async def update_user(
    db: AsyncSession,
    user: User,
    **kwargs
) -> User:
    
    from app.utils.validators import sanitize_telegram_name
    for field, value in kwargs.items():
        if field in ("first_name", "last_name"):
            value = sanitize_telegram_name(value)
        if hasattr(user, field):
            setattr(user, field, value)
    
    user.updated_at = datetime.utcnow()
    await db.commit()
    await db.refresh(user)
    
    return user


async def add_user_balance(
    db: AsyncSession,
    user: User,
    amount_kopeks: int,
    description: str = "Пополнение баланса",
    create_transaction: bool = True,
    transaction_type: TransactionType = TransactionType.DEPOSIT,
    bot = None
) -> bool:
    try:
        old_balance = user.balance_kopeks
        user.balance_kopeks += amount_kopeks
        user.updated_at = datetime.utcnow()
        
        if create_transaction:
            from app.database.crud.transaction import create_transaction as create_trans

            await create_trans(
                db=db,
                user_id=user.id,
                type=transaction_type,
                amount_kopeks=amount_kopeks,
                description=description
            )
        
        await db.commit()
        await db.refresh(user)
        
        
        logger.info(f"💰 Баланс пользователя {user.telegram_id} изменен: {old_balance} → {user.balance_kopeks} (изменение: +{amount_kopeks})")
        return True
        
    except Exception as e:
        logger.error(f"Ошибка изменения баланса пользователя {user.id}: {e}")
        await db.rollback()
        return False


async def add_user_balance_by_id(
    db: AsyncSession,
    telegram_id: int,
    amount_kopeks: int,
    description: str = "Пополнение баланса",
    transaction_type: TransactionType = TransactionType.DEPOSIT,
) -> bool:
    try:
        user = await get_user_by_telegram_id(db, telegram_id)
        if not user:
            logger.error(f"Пользователь с telegram_id {telegram_id} не найден")
            return False
        
        return await add_user_balance(
            db,
            user,
            amount_kopeks,
            description,
            transaction_type=transaction_type,
        )
        
    except Exception as e:
        logger.error(f"Ошибка пополнения баланса пользователя {telegram_id}: {e}")
        return False


async def subtract_user_balance(
    db: AsyncSession,
    user: User,
    amount_kopeks: int,
    description: str,
    create_transaction: bool = False,
    payment_method: Optional[PaymentMethod] = None,
    *,
    consume_promo_offer: bool = False,
    commit: bool = True,
) -> bool:
    logger.info(f"💸 ОТЛАДКА subtract_user_balance:")
    logger.info(f"   👤 User ID: {user.id} (TG: {user.telegram_id})")
    logger.info(f"   💰 Баланс до списания: {user.balance_kopeks} копеек")
    logger.info(f"   💸 Сумма к списанию: {amount_kopeks} копеек")
    logger.info(f"   📝 Описание: {description}")
    
    log_context: Optional[Dict[str, object]] = None
    if consume_promo_offer:
        try:
            current_percent = int(getattr(user, "promo_offer_discount_percent", 0) or 0)
        except (TypeError, ValueError):
            current_percent = 0

        if current_percent > 0:
            source = getattr(user, "promo_offer_discount_source", None)
            log_context = {
                "offer_id": None,
                "percent": current_percent,
                "source": source,
                "effect_type": None,
                "details": {
                    "reason": "manual_charge",
                    "description": description,
                    "amount_kopeks": amount_kopeks,
                },
            }
            try:
                offer = await get_latest_claimed_offer_for_user(db, user.id, source)
            except Exception as lookup_error:  # pragma: no cover - defensive logging
                logger.warning(
                    "Failed to fetch latest claimed promo offer for user %s: %s",
                    user.id,
                    lookup_error,
                )
                offer = None

            if offer:
                log_context["offer_id"] = offer.id
                log_context["effect_type"] = offer.effect_type
                if not log_context["percent"] and offer.discount_percent:
                    log_context["percent"] = offer.discount_percent

    if user.balance_kopeks < amount_kopeks:
        logger.error(f"   ❌ НЕДОСТАТОЧНО СРЕДСТВ!")
        return False

    try:
        old_balance = user.balance_kopeks
        user.balance_kopeks -= amount_kopeks

        if consume_promo_offer and getattr(user, "promo_offer_discount_percent", 0):
            user.promo_offer_discount_percent = 0
            user.promo_offer_discount_source = None
            user.promo_offer_discount_expires_at = None

        user.updated_at = datetime.utcnow()

        if commit:
            await db.commit()
            await db.refresh(user)
        else:
            # Defer the commit to the caller so the balance change can land in
            # the SAME DB transaction as the subscription/transaction rows.
            # Prevents charging money without persisting the subscription.
            await db.flush()

        if create_transaction:
            from app.database.crud.transaction import (
                create_transaction as create_trans,
            )

            await create_trans(
                db=db,
                user_id=user.id,
                type=TransactionType.WITHDRAWAL,
                amount_kopeks=amount_kopeks,
                description=description,
                payment_method=payment_method,
            )

        if consume_promo_offer and log_context:
            try:
                await log_promo_offer_action(
                    db,
                    user_id=user.id,
                    offer_id=log_context.get("offer_id"),
                    action="consumed",
                    source=log_context.get("source"),
                    percent=log_context.get("percent"),
                    effect_type=log_context.get("effect_type"),
                    details=log_context.get("details"),
                )
            except Exception as log_error:  # pragma: no cover - defensive logging
                logger.warning(
                    "Failed to record promo offer consumption log for user %s: %s",
                    user.id,
                    log_error,
                )
                try:
                    await db.rollback()
                except Exception as rollback_error:  # pragma: no cover - defensive logging
                    logger.warning(
                        "Failed to rollback session after promo offer consumption log failure: %s",
                        rollback_error,
                    )

        logger.error(f"   ✅ Средства списаны: {old_balance} → {user.balance_kopeks}")
        return True
        
    except Exception as e:
        logger.error(f"   ❌ ОШИБКА СПИСАНИЯ: {e}")
        await db.rollback()
        return False


async def cleanup_expired_promo_offer_discounts(db: AsyncSession) -> int:
    now = datetime.utcnow()
    result = await db.execute(
        select(User).where(
            User.promo_offer_discount_percent > 0,
            User.promo_offer_discount_expires_at.isnot(None),
            User.promo_offer_discount_expires_at <= now,
        )
    )
    users = result.scalars().all()
    if not users:
        return 0

    log_payloads: List[Dict[str, object]] = []

    for user in users:
        try:
            percent = int(getattr(user, "promo_offer_discount_percent", 0) or 0)
        except (TypeError, ValueError):
            percent = 0

        source = getattr(user, "promo_offer_discount_source", None)
        offer_id = None
        effect_type = None

        if source:
            try:
                offer = await get_latest_claimed_offer_for_user(db, user.id, source)
            except Exception as lookup_error:  # pragma: no cover - defensive logging
                logger.warning(
                    "Failed to fetch latest claimed promo offer for user %s during expiration cleanup: %s",
                    user.id,
                    lookup_error,
                )
                offer = None

            if offer:
                offer_id = offer.id
                effect_type = offer.effect_type
                if not percent and offer.discount_percent:
                    percent = offer.discount_percent

        log_payloads.append(
            {
                "user_id": user.id,
                "offer_id": offer_id,
                "source": source,
                "percent": percent,
                "effect_type": effect_type,
            }
        )

        user.promo_offer_discount_percent = 0
        user.promo_offer_discount_source = None
        user.promo_offer_discount_expires_at = None
        user.updated_at = now

    await db.commit()

    for payload in log_payloads:
        user_id = payload.get("user_id")
        if not user_id:
            continue
        try:
            await log_promo_offer_action(
                db,
                user_id=user_id,
                offer_id=payload.get("offer_id"),
                action="disabled",
                source=payload.get("source"),
                percent=payload.get("percent"),
                effect_type=payload.get("effect_type"),
                details={"reason": "offer_expired"},
            )
        except Exception as log_error:  # pragma: no cover - defensive logging
            logger.warning(
                "Failed to log promo offer expiration for user %s: %s",
                user_id,
                log_error,
            )
            try:
                await db.rollback()
            except Exception as rollback_error:  # pragma: no cover - defensive logging
                logger.warning(
                    "Failed to rollback session after promo offer expiration log failure: %s",
                    rollback_error,
                )

    return len(users)


async def get_users_list(
    db: AsyncSession,
    offset: int = 0,
    limit: int = 50,
    search: Optional[str] = None,
    status: Optional[UserStatus] = None,
    order_by_balance: bool = False,
    order_by_traffic: bool = False,
    order_by_last_activity: bool = False,
    order_by_total_spent: bool = False,
    order_by_purchase_count: bool = False
) -> List[User]:
    
    query = select(User).options(
        selectinload(User.subscription),
        selectinload(User.promo_group),
        selectinload(User.referrer),
    )
    
    if status:
        query = query.where(User.status == status.value)
    
    if search:
        search_term = f"%{search}%"
        conditions = [
            User.first_name.ilike(search_term),
            User.last_name.ilike(search_term),
            User.username.ilike(search_term),
            User.email.ilike(search_term)
        ]

        if search.isdigit():
            try:
                search_int = int(search)
                # Добавляем условие поиска по telegram_id, который является BigInteger
                # и может содержать большие значения, в отличие от User.id (INTEGER)
                conditions.append(User.telegram_id == search_int)
            except ValueError:
                # Если не удалось преобразовать в int, просто ищем по текстовым полям
                pass

        query = query.where(or_(*conditions))

    sort_flags = [
        order_by_balance,
        order_by_traffic,
        order_by_last_activity,
        order_by_total_spent,
        order_by_purchase_count,
    ]
    if sum(int(flag) for flag in sort_flags) > 1:
        logger.debug(
            "Выбрано несколько сортировок пользователей — применяется приоритет: трафик > траты > покупки > баланс > активность"
        )

    transactions_stats = None
    if order_by_total_spent or order_by_purchase_count:
        from app.database.models import Transaction

        transactions_stats = (
            select(
                Transaction.user_id.label("user_id"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                Transaction.type == TransactionType.SUBSCRIPTION_PAYMENT.value,
                                Transaction.amount_kopeks,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("total_spent"),
                func.coalesce(
                    func.sum(
                        case(
                            (
                                Transaction.type == TransactionType.SUBSCRIPTION_PAYMENT.value,
                                1,
                            ),
                            else_=0,
                        )
                    ),
                    0,
                ).label("purchase_count"),
            )
            .where(Transaction.is_completed.is_(True))
            .group_by(Transaction.user_id)
            .subquery()
        )
        query = query.outerjoin(transactions_stats, transactions_stats.c.user_id == User.id)

    if order_by_traffic:
        traffic_sort = func.coalesce(Subscription.traffic_used_gb, 0.0)
        query = query.outerjoin(Subscription, Subscription.user_id == User.id)
        query = query.order_by(traffic_sort.desc(), User.created_at.desc())
    elif order_by_total_spent:
        order_column = func.coalesce(transactions_stats.c.total_spent, 0)
        query = query.order_by(order_column.desc(), User.created_at.desc())
    elif order_by_purchase_count:
        order_column = func.coalesce(transactions_stats.c.purchase_count, 0)
        query = query.order_by(order_column.desc(), User.created_at.desc())
    elif order_by_balance:
        query = query.order_by(User.balance_kopeks.desc(), User.created_at.desc())
    elif order_by_last_activity:
        query = query.order_by(nullslast(User.last_activity.desc()), User.created_at.desc())
    else:
        query = query.order_by(User.created_at.desc())
    
    query = query.offset(offset).limit(limit)
    
    result = await db.execute(query)
    users = result.scalars().all()
    
    # Загружаем дополнительные зависимости для всех пользователей
    for user in users:
        if user and user.subscription:
            # Загружаем дополнительные зависимости для subscription
            _ = user.subscription.is_active
    
    return users


async def get_users_count(
    db: AsyncSession,
    status: Optional[UserStatus] = None,
    search: Optional[str] = None
) -> int:
    
    query = select(func.count(User.id))
    
    if status:
        query = query.where(User.status == status.value)
    
    if search:
        search_term = f"%{search}%"
        conditions = [
            User.first_name.ilike(search_term),
            User.last_name.ilike(search_term),
            User.username.ilike(search_term),
            User.email.ilike(search_term)
        ]

        if search.isdigit():
            try:
                search_int = int(search)
                # Добавляем условие поиска по telegram_id, который является BigInteger
                # и может содержать большие значения, в отличие от User.id (INTEGER)
                conditions.append(User.telegram_id == search_int)
            except ValueError:
                # Если не удалось преобразовать в int, просто ищем по текстовым полям
                pass

        query = query.where(or_(*conditions))

    result = await db.execute(query)
    return result.scalar()


async def get_users_spending_stats(
    db: AsyncSession,
    user_ids: List[int]
) -> Dict[int, Dict[str, int]]:
    if not user_ids:
        return {}

    from app.database.models import Transaction

    stats_query = (
        select(
            Transaction.user_id,
            func.coalesce(
                func.sum(
                    case(
                        (
                            Transaction.type == TransactionType.SUBSCRIPTION_PAYMENT.value,
                            Transaction.amount_kopeks,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("total_spent"),
            func.coalesce(
                func.sum(
                    case(
                        (
                            Transaction.type == TransactionType.SUBSCRIPTION_PAYMENT.value,
                            1,
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("purchase_count"),
        )
        .where(
            Transaction.user_id.in_(user_ids),
            Transaction.is_completed.is_(True),
        )
        .group_by(Transaction.user_id)
    )

    result = await db.execute(stats_query)
    rows = result.all()

    return {
        row.user_id: {
            "total_spent": int(row.total_spent or 0),
            "purchase_count": int(row.purchase_count or 0),
        }
        for row in rows
    }


async def get_referrals(db: AsyncSession, user_id: int) -> List[User]:
    result = await db.execute(
        select(User)
        .options(
            selectinload(User.subscription),
            selectinload(User.user_promo_groups).selectinload(UserPromoGroup.promo_group),
            selectinload(User.referrer),
            selectinload(User.promo_group),
        )
        .where(User.referred_by_id == user_id)
        .order_by(User.created_at.desc())
    )
    users = result.scalars().all()
    
    # Загружаем дополнительные зависимости для всех пользователей
    for user in users:
        if user and user.subscription:
            # Загружаем дополнительные зависимости для subscription
            _ = user.subscription.is_active
    
    return users


async def get_users_for_promo_segment(db: AsyncSession, segment: str) -> List[User]:
    now = datetime.utcnow()

    base_query = (
        select(User)
        .options(
            selectinload(User.subscription),
            selectinload(User.promo_group),
            selectinload(User.referrer),
        )
        .where(User.status == UserStatus.ACTIVE.value)
    )

    if segment == "no_subscription":
        query = (
            base_query.outerjoin(Subscription, Subscription.user_id == User.id)
            .where(Subscription.id.is_(None))
        )
    else:
        query = base_query.join(Subscription)

        # Пробный доступ «за 1 ₽» (is_paid_trial) для сегментов — триал.
        trial_like = or_(Subscription.is_trial == True, Subscription.is_paid_trial == True)  # noqa: E712
        paid_like = and_(Subscription.is_trial == False, Subscription.is_paid_trial == False)  # noqa: E712
        if segment == "paid_active":
            query = query.where(
                paid_like,
                Subscription.status == SubscriptionStatus.ACTIVE.value,
                Subscription.end_date > now,
            )
        elif segment == "paid_expired":
            query = query.where(
                paid_like,
                or_(
                    Subscription.status == SubscriptionStatus.EXPIRED.value,
                    Subscription.end_date <= now,
                ),
            )
        elif segment == "trial_active":
            query = query.where(
                trial_like,
                Subscription.status == SubscriptionStatus.ACTIVE.value,
                Subscription.end_date > now,
            )
        elif segment == "trial_expired":
            query = query.where(
                trial_like,
                or_(
                    Subscription.status == SubscriptionStatus.EXPIRED.value,
                    Subscription.end_date <= now,
                ),
            )
        else:
            logger.warning("Неизвестный сегмент для промо: %s", segment)
            return []

    result = await db.execute(query.order_by(User.id))
    users = result.scalars().unique().all()
    
    # Загружаем дополнительные зависимости для всех пользователей
    for user in users:
        if user and user.subscription:
            # Загружаем дополнительные зависимости для subscription
            _ = user.subscription.is_active
    
    return users


async def get_inactive_users(db: AsyncSession, months: int = 3) -> List[User]:
    threshold_date = datetime.utcnow() - timedelta(days=months * 30)
    
    result = await db.execute(
        select(User)
        .options(
            selectinload(User.subscription),
            selectinload(User.user_promo_groups).selectinload(UserPromoGroup.promo_group),
            selectinload(User.referrer),
            selectinload(User.promo_group),
        )
        .where(
            and_(
                User.last_activity < threshold_date,
                User.status == UserStatus.ACTIVE.value,
                # Платившие не чистятся: у юзеров кабинета/приложения last_activity
                # раньше не обновлялся, и их сносило при первой же просрочке подписки
                User.has_had_paid_subscription.is_(False),
                # Флаг выше на проде врёт (сотни платящих с false), поэтому сверяемся
                # с деньгами: оплата подписки, пополнение или остаток на балансе
                User.balance_kopeks <= 0,
                ~select(Transaction.id)
                .where(
                    Transaction.user_id == User.id,
                    Transaction.is_completed.is_(True),
                    Transaction.type.in_(
                        [
                            TransactionType.SUBSCRIPTION_PAYMENT.value,
                            TransactionType.DEPOSIT.value,
                        ]
                    ),
                    Transaction.amount_kopeks != 0,
                )
                .exists(),
            )
        )
    )
    users = result.scalars().all()
    
    # Загружаем дополнительные зависимости для всех пользователей
    for user in users:
        if user and user.subscription:
            # Загружаем дополнительные зависимости для subscription
            _ = user.subscription.is_active
    
    return users


async def delete_user(db: AsyncSession, user: User) -> bool:
    user.status = UserStatus.DELETED.value
    user.updated_at = datetime.utcnow()
    
    await db.commit()
    logger.info(f"🗑️ Пользователь {user.telegram_id} помечен как удаленный")
    return True


async def get_users_statistics(db: AsyncSession) -> dict:
    
    total_result = await db.execute(select(func.count(User.id)))
    total_users = total_result.scalar()
    
    active_result = await db.execute(
        select(func.count(User.id)).where(User.status == UserStatus.ACTIVE.value)
    )
    active_users = active_result.scalar()
    
    today = datetime.utcnow().date()
    today_result = await db.execute(
        select(func.count(User.id)).where(
            and_(
                User.created_at >= today,
                User.status == UserStatus.ACTIVE.value
            )
        )
    )
    new_today = today_result.scalar()
    
    week_ago = datetime.utcnow() - timedelta(days=7)
    week_result = await db.execute(
        select(func.count(User.id)).where(
            and_(
                User.created_at >= week_ago,
                User.status == UserStatus.ACTIVE.value
            )
        )
    )
    new_week = week_result.scalar()
    
    month_ago = datetime.utcnow() - timedelta(days=30)
    month_result = await db.execute(
        select(func.count(User.id)).where(
            and_(
                User.created_at >= month_ago,
                User.status == UserStatus.ACTIVE.value
            )
        )
    )
    new_month = month_result.scalar()
    
    return {
        "total_users": total_users,
        "active_users": active_users,
        "blocked_users": total_users - active_users,
        "new_today": new_today,
        "new_week": new_week,
        "new_month": new_month
    }
