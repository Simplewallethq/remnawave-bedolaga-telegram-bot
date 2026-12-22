"""Хеши device_id / telegram_id стёртых аккаунтов: защита от повторного триала.

hash = HMAC-SHA256(TRIAL_HASH_SECRET, value). Без ключа хеши не пишутся
(стирание отвечает 503) и не проверяются — регистрация работает как раньше.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from typing import Optional

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.crud.device_link import get_device_link
from app.database.crud.subscription import create_trial_denied_subscription
from app.database.models import Subscription, TrialUsageHash, User

logger = logging.getLogger(__name__)


def _digest(value: object) -> Optional[str]:
    secret = settings.get_trial_hash_secret()
    if secret is None:
        return None
    return hmac.new(secret.encode(), str(value).encode(), hashlib.sha256).hexdigest()


async def add_hash(db: AsyncSession, kind: str, value: object) -> None:
    """Без commit: пишется в транзакции стирания."""
    digest = _digest(value)
    if digest is None:
        raise RuntimeError("TRIAL_HASH_SECRET is not configured")
    await db.execute(
        pg_insert(TrialUsageHash.__table__)
        .values(kind=kind, hash=digest)
        .on_conflict_do_nothing(index_elements=["kind", "hash"])
    )


async def hash_exists(db: AsyncSession, kind: str, value: object) -> bool:
    digest = _digest(value)
    if digest is None:
        return False
    result = await db.execute(
        select(TrialUsageHash.id).where(TrialUsageHash.kind == kind, TrialUsageHash.hash == digest)
    )
    return result.first() is not None


async def is_device_trial_used(db: AsyncSession, device_id: Optional[str]) -> bool:
    """Устройство уже получало триал: привязано к подписке или было у стёртого аккаунта."""
    if not device_id:
        return False
    return await get_device_link(db, device_id) is not None or await hash_exists(
        db, TrialUsageHash.KIND_DEVICE, device_id
    )


async def deny_trial_if_erased(db: AsyncSession, user: User) -> bool:
    """Новый пользователь с Telegram id стёртого аккаунта получает заглушку вместо триала."""
    if user.telegram_id is None or not await hash_exists(
        db, TrialUsageHash.KIND_TELEGRAM, user.telegram_id
    ):
        return False
    has_subscription = await db.execute(select(Subscription.id).where(Subscription.user_id == user.id))
    if has_subscription.first() is not None:
        return False
    logger.info("🚫 Telegram id пользователя %s был у стёртого аккаунта — триал не выдаётся", user.id)
    await create_trial_denied_subscription(db, user.id)
    return True
