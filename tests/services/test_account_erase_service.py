"""Стирание аккаунта на SQLite: Remnawave и провайдеры платежей замоканы."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.services.payment_service as payment_service_module
import app.services.referral_service as referral_service
import app.services.remnawave_service as remnawave_service_module
import app.webapi.routes.auth_otp as auth_otp
import app.webapi.routes.iap as iap
from app.config import settings
from app.database.crud.trial_usage_hash import deny_trial_if_erased
from app.database.crud.user import create_user, create_web_user, get_inactive_users, get_user_by_telegram_id
from app.database.models import (
    AdCampaignVisit,
    AndroidRateRequestClick,
    AppleIapTransaction,
    Base,
    CabinetOtp,
    CloudPaymentsPayment,
    ConstructorStartSource,
    DedicatedIpSlot,
    DeviceBindingCode,
    DeviceLink,
    DiscountOffer,
    InteractiveNotificationLog,
    OnePaymentBinding,
    PlategaSubscription,
    ReferralEarning,
    ShareToken,
    Subscription,
    SubscriptionTemporaryAccess,
    SupportAuditLog,
    Ticket,
    TicketMessage,
    Transaction,
    TrialUsageHash,
    User,
    UserOAuthIdentity,
    UserStatus,
)
from app.external.remnawave_api import RemnaWaveAPIError
from app.services import account_erase_service as erase
from app.services.apple_iap_service import AppleIapVerifiedTransaction
from app.services.user_service import UserService
from app.webapi.schemas.auth_otp import AppOtpVerifyRequest
from app.webapi.schemas.iap import AppleIapVerifyRequest

EMAIL = "person@example.com"
TG_ID = 555
UUID = "rw-uuid-1"


@pytest.fixture(autouse=True)
def _secret(monkeypatch):
    monkeypatch.setattr(settings, "TRIAL_HASH_SECRET", "s" * 32)


@pytest.fixture
def remnawave(monkeypatch):
    api = SimpleNamespace(
        reset_user_devices=AsyncMock(return_value=True),
        delete_user=AsyncMock(return_value=True),
    )

    class _FakeRemnaWaveService:
        @asynccontextmanager
        async def get_api_client(self):
            yield api

    monkeypatch.setattr(remnawave_service_module, "RemnaWaveService", _FakeRemnaWaveService)
    return api


@pytest.fixture
def platega_cancel(monkeypatch):
    cancel = AsyncMock(return_value={"already_cancelled": False})
    monkeypatch.setattr(
        payment_service_module,
        "PaymentService",
        lambda: SimpleNamespace(cancel_platega_subscription=cancel),
    )
    return cancel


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


async def _count(db: AsyncSession, model, *where) -> int:
    return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def _seed(db: AsyncSession) -> User:
    user = await create_web_user(db, email=EMAIL, password_hash="hash", first_name="Ann")
    admin = await create_web_user(db, email="admin@example.com", password_hash="hash")
    user.telegram_id = TG_ID
    user.username = "ann"
    user.remnawave_uuid = UUID
    user.vless_uuid = "vless"
    user.balance_kopeks = 500
    now = datetime.utcnow()
    subscription = Subscription(
        user_id=user.id,
        end_date=now + timedelta(days=30),
        subscription_url="https://sub/old",
        remnawave_short_uuid="short",
        autopay_enabled=True,
    )
    db.add(subscription)
    await db.flush()
    ticket = Ticket(user_id=user.id, title="help")
    db.add(ticket)
    await db.flush()
    db.add_all(
        [
            DeviceLink(subscription_id=subscription.id, device_id="dev-1"),
            DeviceLink(subscription_id=subscription.id, device_id="dev-2", revoked_at=now),
            DeviceBindingCode(subscription_id=subscription.id, code="ABC123", expires_at=now + timedelta(hours=1)),
            ShareToken(subscription_id=subscription.id, token="tok", share_code="SHARE1"),
            UserOAuthIdentity(user_id=user.id, provider="yandex", provider_user_id="y1", email=EMAIL),
            CabinetOtp(email=EMAIL, hashed_code="x", expires_at=now + timedelta(minutes=5)),
            TicketMessage(ticket_id=ticket.id, user_id=user.id, message_text="my data"),
            TicketMessage(ticket_id=ticket.id, user_id=admin.id, message_text="admin reply", is_from_admin=True),
            SupportAuditLog(actor_telegram_id=1, action="reply", ticket_id=ticket.id, target_user_id=user.id),
            Transaction(user_id=user.id, type="subscription_payment", amount_kopeks=0, external_id="apple-txn-1"),
            AppleIapTransaction(
                user_id=user.id,
                transaction_id="apple-txn-1",
                original_transaction_id="apple-orig-1",
                product_id="monthly",
                environment="Sandbox",
                expires_date=now + timedelta(days=30),
                purchase_date=now,
            ),
            CloudPaymentsPayment(user_id=user.id, invoice_id="cp-1", amount_kopeks=100, email=EMAIL, card_last_four="4242"),
            PlategaSubscription(
                user_id=user.id, active_user_id=user.id, platega_subscription_id="pl-1", amount_kopeks=100, status="ACTIVE"
            ),
            OnePaymentBinding(user_id=user.id, active_user_id=user.id, token="sbp-token", status="ACTIVE"),
        ]
    )
    await db.commit()
    return user


async def _assert_untouched(db: AsyncSession, user_id: int) -> None:
    db.expire_all()
    user = await db.get(User, user_id)
    assert user.status == UserStatus.ACTIVE.value
    assert user.email == EMAIL and user.telegram_id == TG_ID
    assert await _count(db, DeviceLink) == 2
    assert await _count(db, TrialUsageHash) == 0
    assert (await db.execute(select(Subscription.subscription_url))).scalar_one() == "https://sub/old"


# ---------------------------------------------------------------- 3.1 инвентаризация


def test_every_fk_table_is_classified():
    referencing = {
        table.name
        for table in Base.metadata.tables.values()
        for fk in table.foreign_keys
        if fk.column.table.name in ("users", "subscriptions")
    }
    delete_tables = set(erase.DELETE_TABLES)

    assert referencing - erase.KEEP_TABLES - delete_tables == set(), "новая таблица: добавьте в KEEP_TABLES или DELETE_TABLES"
    assert (erase.KEEP_TABLES | delete_tables) - referencing == set()
    assert erase.KEEP_TABLES & delete_tables == set()
    for name, columns in erase.PERSONAL_COLUMNS.items():
        assert name in erase.KEEP_TABLES
        assert set(columns) <= set(Base.metadata.tables[name].c.keys())


# ---------------------------------------------------------------- 3.2 сервис


async def test_erase_removes_access_and_personal_data(remnawave, platega_cancel):
    async with _db() as db:
        user = await _seed(db)
        user_id = user.id

        assert await erase.erase_user(db, user_id) is True

        remnawave.reset_user_devices.assert_awaited_once_with(UUID)
        remnawave.delete_user.assert_awaited_once_with(UUID)
        platega_cancel.assert_awaited_once()
        db.expire_all()
        user = await db.get(User, user_id)
        assert user.status == UserStatus.ERASED.value
        assert user.email is None and user.telegram_id is None and user.remnawave_uuid is None
        subscription = (await db.execute(select(Subscription))).scalar_one()
        assert subscription.subscription_url is None and subscription.remnawave_short_uuid is None
        assert subscription.status == "expired" and subscription.autopay_enabled is False
        for model in (DeviceLink, DeviceBindingCode, ShareToken, UserOAuthIdentity, CabinetOtp, Ticket, TicketMessage, AppleIapTransaction):
            assert await _count(db, model) == 0, model.__tablename__
        assert await _count(db, Transaction, Transaction.user_id == user_id) == 1
        assert (await db.execute(select(SupportAuditLog.ticket_id))).scalar_one() is None
        payment = (await db.execute(select(CloudPaymentsPayment))).scalar_one()
        assert payment.user_id == user_id and payment.email is None and payment.card_last_four is None
        binding = (await db.execute(select(OnePaymentBinding))).scalar_one()
        assert binding.status == OnePaymentBinding.STATUS_CANCELLED and binding.active_user_id is None
        kinds = (await db.execute(select(TrialUsageHash.kind, TrialUsageHash.hash))).all()
        assert sorted(kind for kind, _ in kinds) == ["device", "device", "telegram"]
        assert not {"dev-1", "dev-2", str(TG_ID)} & {digest for _, digest in kinds}


async def test_repeat_erase_is_a_noop(remnawave, platega_cancel):
    async with _db() as db:
        user = await _seed(db)
        await erase.erase_user(db, user.id)
        remnawave.delete_user.reset_mock()

        assert await erase.erase_user(db, user.id) is True
        remnawave.delete_user.assert_not_awaited()


async def test_unknown_user_returns_false():
    async with _db() as db:
        assert await erase.erase_user(db, 12345) is False


async def test_remnawave_404_counts_as_deleted(remnawave, platega_cancel):
    remnawave.delete_user.side_effect = RemnaWaveAPIError("not found", status_code=404)
    async with _db() as db:
        user = await _seed(db)
        assert await erase.erase_user(db, user.id) is True


@pytest.mark.parametrize(
    "breakage",
    [
        lambda api: setattr(api.delete_user, "side_effect", RemnaWaveAPIError("down", status_code=500)),
        lambda api: setattr(api.reset_user_devices, "return_value", False),
    ],
)
async def test_remnawave_failure_leaves_db_unchanged(remnawave, platega_cancel, breakage):
    breakage(remnawave)
    async with _db() as db:
        user = await _seed(db)
        with pytest.raises(erase.AccountEraseError):
            await erase.erase_user(db, user.id)
        await _assert_untouched(db, user.id)


@pytest.mark.parametrize(
    "breakage, match",
    [
        (lambda cancel: setattr(cancel, "return_value", None), "platega"),
        (lambda cancel: setattr(cancel, "side_effect", RuntimeError("db down")), "recurring"),
    ],
)
async def test_cancel_failure_stops_before_remnawave_and_retry_completes(remnawave, platega_cancel, breakage, match):
    breakage(platega_cancel)
    async with _db() as db:
        user_id = (await _seed(db)).id
        with pytest.raises(erase.AccountEraseError, match=match):
            await erase.erase_user(db, user_id)
        remnawave.reset_user_devices.assert_not_awaited()
        remnawave.delete_user.assert_not_awaited()
        await _assert_untouched(db, user_id)

        platega_cancel.side_effect = None
        platega_cancel.return_value = {"already_cancelled": False}
        assert await erase.erase_user(db, user_id) is True
        remnawave.delete_user.assert_awaited_once_with(UUID)
        db.expire_all()
        assert (await db.get(User, user_id)).status == UserStatus.ERASED.value


async def test_status_is_rechecked_under_lock(remnawave, platega_cancel):
    """Параллельное стирание закончилось, пока этот запрос ходил в Remnawave."""
    async with _db() as db:
        user = await _seed(db)
        user_id = user.id

        async def _erased_meanwhile(uuid):
            await db.execute(update(User).where(User.id == user_id).values(status=UserStatus.ERASED.value))
            await db.commit()
            return True

        remnawave.delete_user.side_effect = _erased_meanwhile
        assert await erase.erase_user(db, user_id) is True

        db.expire_all()
        assert (await db.get(User, user_id)).email == EMAIL  # второй проход ничего не стирал
        assert await _count(db, TrialUsageHash) == 0


async def test_missing_secret_blocks_erase_but_not_repeat(monkeypatch, remnawave):
    monkeypatch.setattr(settings, "TRIAL_HASH_SECRET", "")
    async with _db() as db:
        user = await _seed(db)
        with pytest.raises(erase.AccountEraseError, match="TRIAL_HASH_SECRET"):
            await erase.erase_user(db, user.id)
        remnawave.delete_user.assert_not_awaited()

        user.status = UserStatus.ERASED.value
        await db.commit()
        assert await erase.erase_user(db, user.id) is True


# ---------------------------------------------------------------- 3.3 обезличивание


async def test_every_user_column_outside_keep_is_reset(remnawave, platega_cancel):
    async with _db() as db:
        user = await _seed(db)
        user.signup_attribution = {"utm_source": "x"}
        user.last_app_name = "letoIOS/1.0"
        await db.commit()

        user_id = user.id
        promo_group_id = user.promo_group_id
        await erase.erase_user(db, user_id)

        db.expire_all()
        user = await db.get(User, user_id)
        # Postgres has users.promo_group_id NOT NULL (universal_migration); SQLite here doesn't.
        assert promo_group_id is not None and user.promo_group_id == promo_group_id
        for column in User.__table__.columns:
            if column.name in erase.KEEP_USER_COLUMNS:
                continue
            default = column.default.arg if column.default is not None and column.default.is_scalar else None
            assert getattr(user, column.key) == default, column.name
        assert user.balance_kopeks == 500


# ---------------------------------------------------------------- 3.4 повторный вход


async def test_otp_login_after_erase_creates_new_user_without_trial(monkeypatch, remnawave, platega_cancel):
    for name in ("_verify_registration_code", "_provision_remnawave", "ensure_remnawave_account"):
        monkeypatch.setattr(auth_otp, name, AsyncMock())
    async with _db() as db:
        old = await _seed(db)
        await erase.erase_user(db, old.id)

        response = await auth_otp.verify_otp(
            AppOtpVerifyRequest(email=EMAIL, code="123456", device_id="dev-1"), None, db
        )

        assert response.user_id != old.id
        new_subscription = (
            await db.execute(select(Subscription).where(Subscription.user_id == response.user_id))
        ).scalar_one()
        assert new_subscription.used_trial_failed is True
        assert (await db.get(User, old.id)).status == UserStatus.ERASED.value


async def test_start_after_erase_creates_new_user_without_trial(remnawave, platega_cancel):
    async with _db() as db:
        old = await _seed(db)
        await erase.erase_user(db, old.id)

        # /start ищет пользователя по Telegram id; стёртый не находится.
        assert await get_user_by_telegram_id(db, TG_ID) is None
        user = await create_user(db, telegram_id=TG_ID, language="ru")
        assert await deny_trial_if_erased(db, user) is True

        assert user.id != old.id
        subscription = (await db.execute(select(Subscription).where(Subscription.user_id == user.id))).scalar_one()
        assert subscription.used_trial_failed is True


# ---------------------------------------------------------------- 3.5 Apple IAP


async def test_apple_restore_on_new_account_after_erase(monkeypatch, remnawave, platega_cancel):
    async with _db() as db:
        old = await _seed(db)
        await erase.erase_user(db, old.id)
        new = await create_web_user(db, email="new@example.com", password_hash="x")
        verified = AppleIapVerifiedTransaction(
            transaction_id="apple-txn-1",
            original_transaction_id="apple-orig-1",
            product_id="monthly",
            expires_date=datetime.utcnow() + timedelta(days=30),
            purchase_date=datetime.utcnow(),
            environment="Sandbox",
        )
        monkeypatch.setattr(iap.apple_iap_verification_service, "verify_transaction", lambda jws: verified)
        activate = AsyncMock(return_value=SimpleNamespace(id=1, end_date=verified.expires_date))
        monkeypatch.setattr(iap, "activate_apple_iap_transaction", activate)
        monkeypatch.setattr(iap, "SubscriptionService", lambda: SimpleNamespace(is_configured=False))

        response = await iap.verify_apple_iap(
            AppleIapVerifyRequest(user_id=new.id, transaction_jws="jws"), None, db
        )

        assert response.status == "ok"
        assert activate.await_args.kwargs["user"].id == new.id
        assert await _count(db, Transaction, Transaction.user_id == old.id) == 1


# ---------------------------------------------------------------- 3.6 фоновые задачи


async def test_inactive_cleanup_skips_erased_users(monkeypatch):
    async with _db() as db:
        old = datetime.utcnow() - timedelta(days=400)
        erased = await create_web_user(db, email="erased@example.com", password_hash="x")
        free = await create_web_user(db, email="free@example.com", password_hash="x")
        erased.status = UserStatus.ERASED.value
        erased.last_activity = old
        free.last_activity = old
        await db.commit()

        assert [u.id for u in await get_inactive_users(db, months=3)] == [free.id]

        service = UserService()
        delete_account = AsyncMock(return_value=True)
        monkeypatch.setattr(service, "delete_user_account", delete_account)
        assert await service.cleanup_inactive_users(db, months=3) == 1
        assert [c.args[1] for c in delete_account.await_args_list] == [free.id]


# ---------------------------------------------------------------- 5.1 только свои данные


async def test_erasing_user_without_subscription_keeps_other_users_data(remnawave, platega_cancel):
    async with _db() as db:
        other = await _seed(db)
        lonely = await create_web_user(db, email="lonely@example.com", password_hash="x")
        subscription = (await db.execute(select(Subscription))).scalar_one()
        offer = DiscountOffer(user_id=other.id, notification_type="t", expires_at=datetime.utcnow() + timedelta(days=1))
        db.add(offer)
        await db.flush()
        db.add(
            SubscriptionTemporaryAccess(
                subscription_id=subscription.id,
                offer_id=offer.id,
                squad_uuid="sq",
                expires_at=datetime.utcnow() + timedelta(days=1),
            )
        )
        await db.commit()
        models = (DeviceLink, ShareToken, DeviceBindingCode, SubscriptionTemporaryAccess)
        before = {model: await _count(db, model) for model in models}

        assert await erase.erase_user(db, lonely.id) is True

        assert {model: await _count(db, model) for model in models} == before
        remnawave.delete_user.assert_not_awaited()


# ---------------------------------------------------------------- 5.3 стёртый = нет пользователя


async def test_erased_user_is_unknown_to_iap_and_payment_handlers(monkeypatch, remnawave, platega_cancel):
    async with _db() as db:
        user = await _seed(db)
        await erase.erase_user(db, user.id)
        verify = MagicMock()
        monkeypatch.setattr(iap.apple_iap_verification_service, "verify_transaction", verify)

        with pytest.raises(HTTPException) as exc_info:
            await iap.verify_apple_iap(AppleIapVerifyRequest(user_id=user.id, transaction_jws="jws"), None, db)
        assert exc_info.value.status_code == 404
        verify.assert_not_called()
        # Все платёжные обработчики берут пользователя через эту обёртку.
        assert await payment_service_module.get_user_by_id(db, user.id) is None


async def test_erased_referrer_gets_no_commission(remnawave, platega_cancel):
    async with _db() as db:
        referrer = await _seed(db)
        await erase.erase_user(db, referrer.id)
        referral = await create_web_user(db, email="ref@example.com", password_hash="x")
        referral.referred_by_id = referrer_id = referrer.id
        referral_id = referral.id
        await db.commit()

        assert await referral_service.process_referral_topup(db, referral_id, 100_000) is True

        db.expire_all()
        assert (await db.get(User, referrer_id)).balance_kopeks == 500
        assert await _count(db, ReferralEarning) == 0
        assert (await db.get(User, referral_id)).referral_total_topup_kopeks == 100_000


# ---------------------------------------------------------------- 5.4 дочистка


async def test_erase_scrubs_logs_payment_payloads_and_frees_ip_slot(remnawave, platega_cancel):
    async with _db() as db:
        user = await _seed(db)
        subscription = (await db.execute(select(Subscription))).scalar_one()
        subscription.dedicated_ip_squad_uuid = "sq-1"
        payment = (await db.execute(select(CloudPaymentsPayment))).scalar_one()
        payment.metadata_json = {"email": EMAIL}
        payment.callback_payload = {"AccountId": TG_ID}
        db.add_all(
            [
                AdCampaignVisit(telegram_id=TG_ID, raw_payload="c_1", source="tg", campaign_id="c1"),
                InteractiveNotificationLog(slot_key="k", telegram_id=TG_ID, status="sent"),
                AndroidRateRequestClick(telegram_id=TG_ID, review_url="https://x"),
                ConstructorStartSource(telegram_id=TG_ID, source="leto"),
                ConstructorStartSource(telegram_id=999, source="leto"),
                DedicatedIpSlot(slot_no=1, ip="10.0.0.1", squad_uuid="sq-1", status="active", user_id=user.id),
            ]
        )
        await db.commit()
        user_id = user.id

        await erase.erase_user(db, user_id)

        for table in Base.metadata.tables.values():
            if "telegram_id" in table.c:
                rows = (await db.execute(select(func.count()).select_from(table).where(table.c.telegram_id == TG_ID))).scalar_one()
                assert rows == 0, table.name
        assert await _count(db, ConstructorStartSource) == 1
        db.expire_all()
        payment = (await db.execute(select(CloudPaymentsPayment))).scalar_one()
        assert payment.metadata_json is None and payment.callback_payload is None
        assert (await db.execute(select(PlategaSubscription.last_callback_payload))).scalar_one() is None
        assert (await db.execute(select(OnePaymentBinding.token))).scalar_one() == ""
        slot = (await db.execute(select(DedicatedIpSlot))).scalar_one()
        assert slot.status == DedicatedIpSlot.STATUS_FREE and slot.user_id is None
        assert (await db.execute(select(Subscription.dedicated_ip_squad_uuid))).scalar_one() is None
        assert (await db.get(User, user_id)).status == UserStatus.ERASED.value
