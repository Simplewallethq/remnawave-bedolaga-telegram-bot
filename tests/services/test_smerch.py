"""Подписи, область запуска и атомарность денег Smerch на настоящей БД."""

import asyncio
import hashlib
import hmac
import json
import os
import uuid
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.database.models import Base, User, SmerchPayment, Transaction
from app.services.smerch_service import SmerchService
from app.services.payment.smerch import SmerchPaymentMixin
from app.services.payment_gateway_router import PaymentGatewayRouter
from app.utils import bot_registry


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_sign_exact_bytes_and_fresh_request_ids():
    service = SmerchService(api_key="test-key", webhook_secret="webhook-key")
    body = '{"description":"Тест","amount":12345}'.encode()
    headers = service.request_headers(
        "post",
        "/api/v1/integration/transactions",
        body,
        timestamp="1710000000",
        request_id="id-1",
    )
    canonical = (
        "POST\n/api/v1/integration/transactions\n\nid-1\n1710000000\n"
        + hashlib.sha256(body).hexdigest()
    )
    assert (
        headers["X-Signature"]
        == hmac.new(b"test-key", canonical.encode(), hashlib.sha256).hexdigest()
    )
    assert headers["X-Signature-Version"] == "v2"
    assert (
        service.request_headers("GET", "/test", b"")["X-Smerch-Request-Id"]
        != service.request_headers("GET", "/test", b"")["X-Smerch-Request-Id"]
    )


def webhook_headers(body):
    canonical = "v1\nevent-1\n1710000000\n" + hashlib.sha256(body).hexdigest()
    return {
        "X-Webhook-Version": "v1",
        "X-Webhook-Id": "event-1",
        "X-Webhook-Timestamp": "1710000000",
        "X-Webhook-Signature": hmac.new(
            b"webhook-key", canonical.encode(), hashlib.sha256
        ).hexdigest(),
    }


def test_webhook_tampering_and_missing_headers():
    service = SmerchService(api_key="test-key", webhook_secret="webhook-key")
    body = b'{"event":"transaction.status_updated"}'
    headers = webhook_headers(body)
    assert service.verify_webhook(body, headers)
    assert not service.verify_webhook(body + b" ", headers)
    assert not service.verify_webhook(body, {})
    headers["X-Webhook-Id"] = "other-event"
    assert not service.verify_webhook(body, headers)


def test_smerch_never_routes_to_other_bots(monkeypatch):
    monkeypatch.setattr(settings, "SMERCH_ENABLED", True)
    monkeypatch.setattr(settings, "SMERCH_API_KEY", "key")
    monkeypatch.setattr(settings, "SMERCH_WEBHOOK_SECRET", "secret")
    monkeypatch.setattr(settings, "SMERCH_ALLOWED_BOT_IDS", "123")
    router = PaymentGatewayRouter()
    # Even a positive global weight or another bot's weight cannot override allowlist.
    monkeypatch.setattr(router, "current_weights", lambda bot_id=None: {"smerch": 1})
    assert router.enabled_gateways("balance_topup", bot_id=123) == ["smerch"]
    assert router.enabled_gateways("balance_topup", bot_id=456) == []
    assert router.enabled_gateways("balance_topup", bot_id=None) == []


@pytest.mark.anyio
async def test_direct_creation_rejects_wrong_bot(monkeypatch):
    monkeypatch.setattr(settings, "SMERCH_ENABLED", True)
    monkeypatch.setattr(settings, "SMERCH_ALLOWED_BOT_IDS", "123")
    service = SmerchPaymentMixin()
    assert (
        await service.create_smerch_payment(
            None,
            user_id=1,
            amount_kopeks=10000,
            description="test",
            metadata={"payment_router": {"bot_id": 456}},
        )
        is None
    )


@pytest.fixture
async def ledger(monkeypatch, tmp_path):
    url = os.environ.get("TEST_SMERCH_DATABASE_URL")
    if not url:
        url = "sqlite+aiosqlite:///" + str(tmp_path / "ledger.db")
    engine = create_async_engine(url, poolclass=NullPool)
    schema = (
        "smerch_test_" + uuid.uuid4().hex[:12]
        if engine.dialect.name == "postgresql"
        else None
    )
    if schema:
        async with engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        await engine.dispose()
        engine = create_async_engine(
            url,
            poolclass=NullPool,
            connect_args={"server_settings": {"search_path": schema}},
        )
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        user = User(telegram_id=1234567, balance_kopeks=500, has_made_first_topup=False)
        db.add(user)
        await db.flush()
        payment = SmerchPayment(
            user_id=user.id,
            order_id="smerch_test_1",
            invoice_id="uuid-1",
            amount_kopeks=10000,
            status="PENDING",
            is_paid=False,
        )
        db.add(payment)
        await db.commit()
        ids = user.id, payment.id

    async def fetch_user(db, uid):
        return await db.get(User, uid)

    monkeypatch.setattr("app.services.payment_service.get_user_by_id", fetch_user)
    monkeypatch.setattr(
        "app.services.payment.smerch._record_router_payment", AsyncMock()
    )
    monkeypatch.setattr(
        "app.services.referral_service.process_referral_topup", AsyncMock()
    )
    monkeypatch.setattr(
        "app.services.user_cart_service.user_cart_service.has_user_cart",
        AsyncMock(return_value=False),
    )
    try:
        yield maker, ids
    finally:
        if schema:
            async with engine.begin() as conn:
                await conn.execute(text(f"DROP SCHEMA {schema} CASCADE"))
        await engine.dispose()


def paid_payload(amount=10000, currency="RUB"):
    return {
        "uuid": "uuid-1",
        "external_id": "smerch_test_1",
        "amount": amount,
        "currency": currency,
        "status": "paid",
    }


@pytest.mark.anyio
async def test_duplicate_and_late_status_cannot_double_credit(ledger):
    maker, (uid, pid) = ledger
    service = SmerchPaymentMixin()
    async with maker() as db:
        payment = await db.get(SmerchPayment, pid)
        assert await service._apply_smerch_status(db, payment, "PAID", paid_payload())
        assert await service._apply_smerch_status(db, payment, "PAID", paid_payload())
        assert await service._apply_smerch_status(
            db, payment, "EXPIRED", paid_payload()
        )
    async with maker() as db:
        assert (await db.get(User, uid)).balance_kopeks == 10500
        assert (await db.get(SmerchPayment, pid)).status == "PAID"
        assert await db.scalar(select(func.count()).select_from(Transaction)) == 1


@pytest.mark.anyio
async def test_paid_webhook_for_erased_user_closes_payment_without_credit(ledger):
    maker, (uid, pid) = ledger
    async with maker() as db:
        (await db.get(User, uid)).status = "erased"
        await db.commit()
        payment = await db.get(SmerchPayment, pid)
        assert await SmerchPaymentMixin()._apply_smerch_status(
            db, payment, "PAID", paid_payload()
        )
    async with maker() as db:
        assert (await db.get(User, uid)).balance_kopeks == 500
        payment = await db.get(SmerchPayment, pid)
        assert not payment.is_paid and payment.status == "FAILED"
        assert await db.scalar(select(func.count()).select_from(Transaction)) == 0


@pytest.mark.anyio
@pytest.mark.parametrize(
    "payload",
    [
        paid_payload(9999),
        paid_payload(currency="USD"),
        {**paid_payload(), "uuid": "other"},
        {**paid_payload(), "amount": "10000"},
    ],
)
async def test_wrong_amount_currency_or_uuid_never_credits(ledger, payload):
    maker, (uid, pid) = ledger
    async with maker() as db:
        payment = await db.get(SmerchPayment, pid)
        assert not await SmerchPaymentMixin()._apply_smerch_status(
            db, payment, "PAID", payload
        )
        assert (await db.get(User, uid)).balance_kopeks == 500
        assert not payment.is_paid


@pytest.mark.anyio
async def test_failed_commit_rolls_back_status_ledger_and_balance(ledger, monkeypatch):
    maker, (uid, pid) = ledger
    async with maker() as db:
        payment = await db.get(SmerchPayment, pid)
        monkeypatch.setattr(
            db, "commit", AsyncMock(side_effect=RuntimeError("commit failed"))
        )
        with pytest.raises(RuntimeError, match="commit failed"):
            await SmerchPaymentMixin()._apply_smerch_status(
                db, payment, "PAID", paid_payload()
            )
        await db.rollback()
    async with maker() as db:
        assert (await db.get(User, uid)).balance_kopeks == 500
        assert not (await db.get(SmerchPayment, pid)).is_paid
        assert await db.scalar(select(func.count()).select_from(Transaction)) == 0


@pytest.mark.anyio
async def test_parallel_webhooks_credit_once_on_postgres(ledger):
    maker, (uid, pid) = ledger
    if maker.kw["bind"].dialect.name != "postgresql":
        pytest.skip("FOR UPDATE concurrency requires PostgreSQL")

    async def apply():
        async with maker() as db:
            payment = await db.get(SmerchPayment, pid)
            return await SmerchPaymentMixin()._apply_smerch_status(
                db, payment, "PAID", paid_payload()
            )

    assert all(await asyncio.gather(*(apply() for _ in range(5))))
    async with maker() as db:
        assert (await db.get(User, uid)).balance_kopeks == 10500
        assert await db.scalar(select(func.count()).select_from(Transaction)) == 1


@pytest.mark.anyio
async def test_pending_ledger_supports_both_existing_and_new_provider(ledger):
    from datetime import datetime, timedelta
    from app.database.models import AurapayPayment
    from app.services.payment_verification_service import (
        _fetch_aurapay_payments,
        _fetch_smerch_payments,
    )

    maker, (uid, pid) = ledger
    async with maker() as db:
        db.add(
            AurapayPayment(
                user_id=uid,
                order_id="aurapay-old",
                invoice_id="old-uuid",
                amount_kopeks=5000,
                status="PENDING",
            )
        )
        await db.commit()
        cutoff = datetime.utcnow() - timedelta(days=1)
        assert len(await _fetch_aurapay_payments(db, cutoff)) == 1
        records = await _fetch_smerch_payments(db, cutoff)
        assert len(records) == 1


@pytest.mark.anyio
async def test_webhook_reads_current_status_instead_of_trusting_late_event(
    ledger, monkeypatch
):
    maker, (uid, pid) = ledger
    current = {**paid_payload(), "status": "pending"}
    monkeypatch.setattr(
        SmerchService, "get_invoice_status", AsyncMock(return_value=current)
    )
    async with maker() as db:
        assert await SmerchPaymentMixin().process_smerch_webhook(
            db,
            {
                "event": "transaction.status_updated",
                "transaction": paid_payload(),
                "_webhook_id": "event-1",
            },
        )
        assert not (await db.get(SmerchPayment, pid)).is_paid
        assert (await db.get(User, uid)).balance_kopeks == 500


@pytest.mark.anyio
async def test_webhook_endpoint_verifies_before_dispatch_and_retries(monkeypatch):
    from starlette.requests import Request
    from app.webserver.payments import create_payment_router

    monkeypatch.setattr(settings, "SMERCH_API_KEY", "key")
    monkeypatch.setattr(settings, "SMERCH_WEBHOOK_SECRET", "webhook-key")
    monkeypatch.setattr(settings, "TRIBUTE_ENABLED", False)
    dispatch = AsyncMock(return_value=True)
    monkeypatch.setattr(
        "app.webserver.payments._process_smerch_service_callback", dispatch
    )
    router = create_payment_router(SimpleNamespace(), SimpleNamespace())
    route = next(
        r
        for r in router.routes
        if r.path == settings.SMERCH_WEBHOOK_PATH and "POST" in r.methods
    )
    body = b'{"event":"transaction.status_updated"}'

    def request(raw, headers):
        async def receive():
            return {"type": "http.request", "body": raw, "more_body": False}

        return Request(
            {
                "type": "http",
                "method": "POST",
                "path": settings.SMERCH_WEBHOOK_PATH,
                "headers": [
                    (k.lower().encode(), v.encode()) for k, v in headers.items()
                ],
            },
            receive,
        )

    assert (
        await route.endpoint(request(body + b" ", webhook_headers(body)))
    ).status_code == 401
    dispatch.assert_not_awaited()
    assert (
        await route.endpoint(request(body, webhook_headers(body)))
    ).status_code == 200
    assert dispatch.await_args.args[1]["_webhook_id"] == "event-1"
    dispatch.return_value = False
    assert (
        await route.endpoint(request(body, webhook_headers(body)))
    ).status_code == 503


def test_balance_handlers_register_with_real_dispatcher():
    from aiogram import Dispatcher
    from app.handlers.balance.main import register_balance_handlers

    dp = Dispatcher()
    register_balance_handlers(dp)
    assert any(
        handler.callback.__name__ == "check_smerch_payment_status"
        for handler in dp.callback_query.handlers
    )


def test_masked_webhook_secret_is_not_configured(monkeypatch):
    monkeypatch.setattr(settings, "SMERCH_API_KEY", "key")
    monkeypatch.setattr(settings, "SMERCH_WEBHOOK_SECRET", "whsec_****************last")
    assert not settings.is_smerch_configured()


@pytest.mark.anyio
async def test_webhook_session_rolls_back_uncommitted_work_on_error(
    ledger, monkeypatch
):
    from app.webserver.payments import _process_smerch_service_callback

    maker, (uid, pid) = ledger
    monkeypatch.setattr("app.database.database.AsyncSessionLocal", maker)

    async def broken_callback(db, payload):
        payment = await db.get(SmerchPayment, pid)
        payment.is_paid = True
        await db.flush()
        raise RuntimeError("processing interrupted")

    with pytest.raises(RuntimeError, match="processing interrupted"):
        await _process_smerch_service_callback(
            SimpleNamespace(process_smerch_webhook=broken_callback), {}
        )
    async with maker() as db:
        assert not (await db.get(SmerchPayment, pid)).is_paid
