"""Хеши устройств и Telegram id стёртых аккаунтов: запись, проверка, отказ в триале."""

from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.database.crud import trial_usage_hash as crud
from app.database.crud.device_link import create_device_link
from app.database.crud.subscription import create_trial_subscription
from app.database.crud.user import create_user, create_web_user
from app.database.models import Base, Subscription, TrialUsageHash
from app.handlers import start

DEVICE = TrialUsageHash.KIND_DEVICE
TELEGRAM = TrialUsageHash.KIND_TELEGRAM


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "TRIAL_HASH_SECRET", "s" * 32)


@asynccontextmanager
async def _db():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with async_sessionmaker(engine, expire_on_commit=False)() as session:
            yield session
    finally:
        await engine.dispose()


async def _rows(db: AsyncSession) -> int:
    return (await db.execute(select(func.count(TrialUsageHash.id)))).scalar_one()


async def test_same_value_same_hash_and_repeat_insert_is_ignored():
    async with _db() as db:
        await crud.add_hash(db, DEVICE, "dev-1")
        await crud.add_hash(db, DEVICE, "dev-1")
        await db.commit()

        assert await _rows(db) == 1
        assert await crud.hash_exists(db, DEVICE, "dev-1")
        assert not await crud.hash_exists(db, DEVICE, "dev-2")
        stored = (await db.execute(select(TrialUsageHash.hash))).scalar_one()
        assert stored != "dev-1" and len(stored) == 64


async def test_kinds_do_not_overlap():
    async with _db() as db:
        await crud.add_hash(db, DEVICE, "777")
        await db.commit()

        assert await crud.hash_exists(db, DEVICE, "777")
        assert not await crud.hash_exists(db, TELEGRAM, 777)


@pytest.mark.parametrize("secret", ["", "short"])
async def test_without_secret_nothing_is_written_or_matched(monkeypatch, secret):
    async with _db() as db:
        await crud.add_hash(db, DEVICE, "dev-1")
        await db.commit()
        monkeypatch.setattr(settings, "TRIAL_HASH_SECRET", secret)

        assert not await crud.hash_exists(db, DEVICE, "dev-1")
        with pytest.raises(RuntimeError, match="TRIAL_HASH_SECRET"):
            await crud.add_hash(db, DEVICE, "dev-2")


async def test_device_trial_used_by_link_or_hash():
    async with _db() as db:
        user = await create_user(db, telegram_id=100, language="ru")
        subscription = await create_trial_subscription(db, user.id)
        await create_device_link(db, subscription.id, "linked")
        await crud.add_hash(db, DEVICE, "hashed")
        await db.commit()

        assert await crud.is_device_trial_used(db, "linked")
        assert await crud.is_device_trial_used(db, "hashed")
        assert not await crud.is_device_trial_used(db, "fresh")
        assert not await crud.is_device_trial_used(db, None)


async def test_device_only_in_hashes_gets_placeholder_in_bot(monkeypatch):
    async with _db() as db:
        await crud.add_hash(db, DEVICE, "dev-1")
        await db.commit()
        user = await create_user(db, telegram_id=100, language="ru")
        await db.refresh(user, ["subscription"])
        trial = AsyncMock(return_value=True)
        monkeypatch.setattr(start, "_auto_activate_trial_and_show_device_selection", trial)
        message = AsyncMock()

        assert await start._activate_trial_or_deny_for_device(None, db, user, "dev-1", message)

        trial.assert_not_awaited()
        message.answer.assert_awaited_once()
        assert "устройства" in message.answer.await_args.args[0]
        assert user.subscription.used_trial_failed


async def test_erased_telegram_id_gets_placeholder_and_no_trial_in_bot(monkeypatch):
    async with _db() as db:
        await crud.add_hash(db, TELEGRAM, 100)
        await db.commit()
        user = await create_user(db, telegram_id=100, language="ru")

        assert await crud.deny_trial_if_erased(db, user)
        await db.refresh(user, ["subscription"])
        assert user.subscription.used_trial_failed
        # Дальше регистрация в боте идёт как обычно, но триал уже не выдаётся.
        trial = AsyncMock(return_value=True)
        monkeypatch.setattr(start, "_auto_activate_trial_and_show_device_selection", trial)
        message = AsyncMock()
        assert await start._activate_trial_or_deny_for_device(None, db, user, "fresh-device", message)
        trial.assert_not_awaited()
        assert "Telegram-аккаунта" in message.answer.await_args.args[0]


async def test_deny_skips_unknown_telegram_id_and_existing_subscription():
    async with _db() as db:
        await crud.add_hash(db, TELEGRAM, 200)
        await db.commit()
        fresh = await create_user(db, telegram_id=100, language="ru")
        subscribed = await create_user(db, telegram_id=200, language="ru", bot_id=1)
        await create_trial_subscription(db, subscribed.id)
        web = await create_web_user(db, email="a@example.com", password_hash="x")

        assert not await crud.deny_trial_if_erased(db, fresh)
        assert not await crud.deny_trial_if_erased(db, subscribed)
        assert not await crud.deny_trial_if_erased(db, web)


async def test_create_user_itself_does_not_deny_so_panel_sync_is_untouched():
    """Синк из панели зовёт create_user и сам создаёт подписку — заглушки быть не должно."""
    async with _db() as db:
        await crud.add_hash(db, TELEGRAM, 100)
        await db.commit()
        user = await create_user(db, telegram_id=100, language="ru")

        subscriptions = await db.execute(select(Subscription.id).where(Subscription.user_id == user.id))
        assert subscriptions.first() is None
