"""Авто-рассылки про конструктор: кому, когда и один раз (Trello #164)."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import settings
from app.database.models import (
    Base,
    BotOwner,
    InteractiveNotificationLog,
    SentNotification,
    Subscription,
    Transaction,
    TransactionType,
    User,
)
from app.services import constructor_promo_mailing_service as module
from app.services.constructor_promo_mailing_service import FREE, PAID, ConstructorPromoMailingService


def _aiosqlite_available() -> bool:
    mod = sys.modules.get("aiosqlite")
    if mod is None:
        try:
            import aiosqlite  # noqa: F401
        except ImportError:
            return False
        mod = sys.modules.get("aiosqlite")
    return hasattr(mod, "DatabaseError")


pytestmark = [
    pytest.mark.anyio,
    pytest.mark.skipif(not _aiosqlite_available(), reason="настоящий aiosqlite недоступен"),
]

# 09.12.2026 19:00 МСК
NOW = datetime(2026, 12, 9, 16, 0)
TODAY = NOW.date()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def sessionmaker(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(module, "AsyncSessionLocal", maker)
    monkeypatch.setattr(settings, "CONSTRUCTOR_PROMO_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "CONSTRUCTOR_PROMO_BOT_USERNAME", "VPNConstructorApp", raising=False)
    monkeypatch.setattr(settings, "CONSTRUCTOR_PROMO_BULK_DAILY_LIMIT", 0, raising=False)
    monkeypatch.setattr(settings, "OWNER_DEFAULT_REVSHARE_PERCENT", 70, raising=False)
    monkeypatch.setattr(ConstructorPromoMailingService, "SEND_DELAY_SECONDS", 0)
    yield maker
    await engine.dispose()


_next_tg = iter(range(1000, 100000))


async def _paid_user(db, *, paid_days_ago: float, active: bool = True, **user_fields) -> User:
    user = User(telegram_id=next(_next_tg), status="active", has_had_paid_subscription=True, **user_fields)
    db.add(user)
    await db.flush()
    db.add(Subscription(
        user_id=user.id, status="active" if active else "expired", is_trial=False,
        start_date=NOW - timedelta(days=paid_days_ago), end_date=NOW + timedelta(days=20 if active else -1),
    ))
    db.add(Transaction(
        user_id=user.id, type=TransactionType.SUBSCRIPTION_PAYMENT.value, amount_kopeks=29000,
        is_completed=True, created_at=NOW - timedelta(days=paid_days_ago),
        completed_at=NOW - timedelta(days=paid_days_ago),
    ))
    await db.commit()
    return user


async def _free_user(db, *, trial_ended_days_ago: float, connected: bool = True, **user_fields) -> User:
    user = User(telegram_id=next(_next_tg), status="active", has_connected_to_vpn=connected, **user_fields)
    db.add(user)
    await db.flush()
    db.add(Subscription(
        user_id=user.id, status="expired", is_trial=True,
        start_date=NOW - timedelta(days=trial_ended_days_ago + 3),
        end_date=NOW - timedelta(days=trial_ended_days_ago),
    ))
    await db.commit()
    return user


async def _ids(maker, audience, mode="auto"):
    async with maker() as db:
        users = await module.constructor_promo_mailing_service.list_candidates(
            db, audience, mode=mode, today=TODAY, now_utc=NOW
        )
    return {user.id for user in users}


async def test_paid_mailing_goes_on_day_14_after_first_payment(sessionmaker):
    async with sessionmaker() as db:
        day_14 = await _paid_user(db, paid_days_ago=14)
        day_13 = await _paid_user(db, paid_days_ago=13)
        late = await _paid_user(db, paid_days_ago=18)  # пропущенный день догоняется
        old = await _paid_user(db, paid_days_ago=60)
        expired = await _paid_user(db, paid_days_ago=14, active=False)

    auto = await _ids(sessionmaker, PAID)
    assert day_14.id in auto and late.id in auto
    assert not auto & {day_13.id, old.id, expired.id}
    assert await _ids(sessionmaker, PAID, "bulk") == {old.id}


async def test_free_mailing_goes_on_day_4_after_trial_to_connected_non_payers(sessionmaker):
    async with sessionmaker() as db:
        day_4 = await _free_user(db, trial_ended_days_ago=4)
        day_3 = await _free_user(db, trial_ended_days_ago=3)
        never_connected = await _free_user(db, trial_ended_days_ago=4, connected=False)
        topped_up = await _free_user(db, trial_ended_days_ago=4, has_made_first_topup=True)
        old = await _free_user(db, trial_ended_days_ago=40)

    auto = await _ids(sessionmaker, FREE)
    assert auto == {day_4.id}
    assert await _ids(sessionmaker, FREE, "bulk") == {old.id}
    assert not ({day_3.id, never_connected.id, topped_up.id} & await _ids(sessionmaker, FREE, "bulk"))


async def test_bot_owners_are_skipped(sessionmaker):
    async with sessionmaker() as db:
        user = await _paid_user(db, paid_days_ago=14)
        # На проде владелец — отдельный аккаунт платформы с тем же Telegram ID;
        # в SQLite telegram_id уникален, поэтому владельцем делаем сам аккаунт.
        db.add(BotOwner(user_id=user.id))
        await db.commit()

    assert user.id not in await _ids(sessionmaker, PAID)


async def test_daily_run_sends_once_and_shifts_when_busy(sessionmaker):
    async with sessionmaker() as db:
        paid = await _paid_user(db, paid_days_ago=14)
        busy = await _paid_user(db, paid_days_ago=14)
        free = await _free_user(db, trial_ended_days_ago=4)
        db.add(SentNotification(user_id=busy.id, subscription_id=busy.id, notification_type="expiring",
                                created_at=NOW - timedelta(hours=2)))
        await db.commit()

    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=77)))
    service = ConstructorPromoMailingService()
    totals = await service.run_daily(bot, now_utc=NOW)

    assert totals["paid"] == {"sent": 1, "failed": 0, "skipped": 1}
    assert totals["free"] == {"sent": 1, "failed": 0, "skipped": 0}
    sent_to = {call.args[0] for call in bot.send_message.await_args_list}
    assert sent_to == {paid.telegram_id, free.telegram_id}

    paid_call = next(c for c in bot.send_message.await_args_list if c.args[0] == paid.telegram_id)
    assert "70% с каждой оплаты" in paid_call.args[1]
    button = paid_call.kwargs["reply_markup"].inline_keyboard[0][0]
    assert button.url == "https://t.me/VPNConstructorApp?start=leto_mail"

    free_call = next(c for c in bot.send_message.await_args_list if c.args[0] == free.telegram_id)
    rows = free_call.kwargs["reply_markup"].inline_keyboard
    assert rows[0][0].callback_data == "referral"
    assert rows[1][0].url == "https://t.me/VPNConstructorApp?start=leto_free"

    # Повторный запуск в тот же день (перезапуск бота) ничего не шлёт.
    assert await service.run_daily(bot, now_utc=NOW) == {}

    # Завтра: отправленным — больше никогда, занятому вчера — сегодня.
    bot.send_message.reset_mock()
    await service.run_daily(bot, now_utc=NOW + timedelta(days=1))
    assert [call.args[0] for call in bot.send_message.await_args_list] == [busy.telegram_id]

    async with sessionmaker() as db:
        logs = (await db.scalars(
            select(InteractiveNotificationLog).where(InteractiveNotificationLog.user_id.isnot(None))
        )).all()
    assert sorted((log.slot_key, log.status) for log in logs) == [
        (FREE.slot_key, "sent"), (PAID.slot_key, "sent"), (PAID.slot_key, "sent"),
    ]
    assert all(log.payload["mode"] == "auto" for log in logs)


async def test_bulk_sends_old_base_up_to_daily_limit(sessionmaker, monkeypatch):
    monkeypatch.setattr(settings, "CONSTRUCTOR_PROMO_BULK_DAILY_LIMIT", 2, raising=False)
    async with sessionmaker() as db:
        old = [await _paid_user(db, paid_days_ago=60 + i) for i in range(3)]

    bot = SimpleNamespace(send_message=AsyncMock(return_value=SimpleNamespace(message_id=1)))
    service = ConstructorPromoMailingService()
    assert (await service.run_daily(bot, now_utc=NOW))["paid"]["sent"] == 2
    assert (await service.run_daily(bot, now_utc=NOW + timedelta(days=1)))["paid"]["sent"] == 1
    assert sorted(c.args[0] for c in bot.send_message.await_args_list) == sorted(u.telegram_id for u in old)


async def test_undelivered_is_not_retried(sessionmaker):
    async with sessionmaker() as db:
        user = await _paid_user(db, paid_days_ago=14)

    bot = SimpleNamespace(send_message=AsyncMock(side_effect=RuntimeError("Forbidden: bot was blocked")))
    service = ConstructorPromoMailingService()
    assert (await service.run_daily(bot, now_utc=NOW))["paid"]["failed"] == 1
    assert user.id not in await _ids(sessionmaker, PAID)


async def test_disabled_promo_does_not_start(sessionmaker, monkeypatch):
    monkeypatch.setattr(settings, "CONSTRUCTOR_PROMO_ENABLED", False, raising=False)
    service = ConstructorPromoMailingService()
    service.start_daily_run(SimpleNamespace())
    assert service._task is None
