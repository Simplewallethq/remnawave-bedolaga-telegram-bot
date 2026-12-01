"""Кабинет: выделенный IP для приложения и сайта (Trello #155)."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.config import settings
from app.database.models import DedicatedIpSlot
from app.services import dedicated_ip_service as dip
from app.services.user_cart_service import user_cart_service
from app.webapi.routes import cabinet as cabinet_module
from app.webapi.schemas.cabinet import DedicatedIpPurchaseRequest, PurchaseRequest


def _user(*, balance: int = 0, days_left: int = 30, is_trial: bool = False):
    subscription = SimpleNamespace(
        id=5,
        user_id=42,
        plan_id=7,
        plan_period_days=30,
        is_trial=is_trial,
        is_paid_trial=False,
        is_partner=False,
        status="active",
        end_date=datetime.utcnow() + timedelta(days=days_left),
    )
    return SimpleNamespace(
        id=42,
        telegram_id=123456,
        language="ru",
        balance_kopeks=balance,
        subscription=subscription,
    )


@pytest.fixture
def feature_on(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(dip, "is_feature_enabled_for", lambda user: True)
    monkeypatch.setattr(dip, "_user_subscription", AsyncMock(side_effect=lambda db, user: user.subscription))
    monkeypatch.setattr(settings, "DEDICATED_IP_PRICE_KOPEKS", 29_000)


def test_purchase_request_accepts_camel_and_snake_case() -> None:
    assert PurchaseRequest(plan_id="plus", dedicatedIp=True).dedicated_ip is True
    assert PurchaseRequest(plan_id="plus", dedicated_ip=True).dedicated_ip is True
    assert PurchaseRequest(plan_id="plus").dedicated_ip is False


@pytest.mark.anyio("asyncio")
async def test_state_unavailable_when_feature_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dip, "is_feature_enabled_for", lambda user: False)
    monkeypatch.setattr(dip, "_user_subscription", AsyncMock(side_effect=lambda db, user: user.subscription))
    state = await dip.cabinet_state(SimpleNamespace(), _user())
    assert state["state"] == "unavailable"
    assert state["ip"] is None


@pytest.mark.anyio("asyncio")
async def test_state_offer_with_remaining_price(monkeypatch: pytest.MonkeyPatch, feature_on) -> None:
    monkeypatch.setattr(dip, "get_user_slot", AsyncMock(return_value=None))
    monkeypatch.setattr(dip, "count_free_slots", AsyncMock(return_value=4))
    state = await dip.cabinet_state(SimpleNamespace(), _user(days_left=15))
    assert state["state"] == "none"
    assert state["eligible"] is True
    assert state["priceKopeks"] == 15_000  # 145 ₽ вверх до 10 ₽
    assert {"periodDays": 90, "priceKopeks": 87_000} in state["periodPrices"]


@pytest.mark.anyio("asyncio")
async def test_state_sold_out_and_trial(monkeypatch: pytest.MonkeyPatch, feature_on) -> None:
    monkeypatch.setattr(dip, "get_user_slot", AsyncMock(return_value=None))
    monkeypatch.setattr(dip, "count_free_slots", AsyncMock(return_value=0))
    assert (await dip.cabinet_state(SimpleNamespace(), _user()))["state"] == "sold_out"

    monkeypatch.setattr(dip, "count_free_slots", AsyncMock(return_value=3))
    trial = await dip.cabinet_state(SimpleNamespace(), _user(is_trial=True))
    assert trial["state"] == "none"
    assert trial["eligible"] is False
    assert trial["priceKopeks"] is None


@pytest.mark.anyio("asyncio")
async def test_state_active_slot(monkeypatch: pytest.MonkeyPatch, feature_on) -> None:
    paid_until = datetime(2027, 1, 1)
    slot = SimpleNamespace(
        status=DedicatedIpSlot.STATUS_ACTIVE, ip="45.136.136.240", paid_until=paid_until,
        hold_until=None, autorenew=True,
    )
    monkeypatch.setattr(dip, "get_user_slot", AsyncMock(return_value=slot))
    state = await dip.cabinet_state(SimpleNamespace(), _user())
    assert state["state"] == "active"
    assert state["ip"] == "45.136.136.240"
    assert state["paidUntil"] == paid_until.isoformat()
    assert state["autorenew"] is True


@pytest.mark.anyio("asyncio")
async def test_buy_ip_from_balance(monkeypatch: pytest.MonkeyPatch, feature_on) -> None:
    monkeypatch.setattr(dip, "get_user_slot", AsyncMock(return_value=None))
    monkeypatch.setattr(dip, "count_free_slots", AsyncMock(return_value=2))
    charge = AsyncMock()
    monkeypatch.setattr(dip, "charge_and_apply", charge)
    monkeypatch.setattr(dip, "cabinet_state", AsyncMock(return_value={"state": "active"}))
    monkeypatch.setattr(cabinet_module, "get_user_by_id", AsyncMock(return_value=None))
    monkeypatch.setattr(cabinet_module.cabinet_service, "build_subscription", lambda user: {"ok": True})

    user = _user(balance=50_000, days_left=30)
    result = await cabinet_module.purchase_dedicated_ip(DedicatedIpPurchaseRequest(), db=SimpleNamespace(), user=user)

    assert result["dedicatedIp"] == {"state": "active"}
    assert charge.await_args.kwargs["price_kopeks"] == 29_000
    assert charge.await_args.kwargs["source"] == dip.SOURCE_CABINET


@pytest.mark.anyio("asyncio")
async def test_buy_ip_needs_method_when_balance_short(monkeypatch: pytest.MonkeyPatch, feature_on) -> None:
    monkeypatch.setattr(dip, "get_user_slot", AsyncMock(return_value=None))
    monkeypatch.setattr(dip, "count_free_slots", AsyncMock(return_value=2))
    with pytest.raises(HTTPException) as error:
        await cabinet_module.purchase_dedicated_ip(
            DedicatedIpPurchaseRequest(), db=SimpleNamespace(), user=_user(balance=0)
        )
    assert error.value.status_code == 402


@pytest.mark.anyio("asyncio")
async def test_buy_ip_creates_invoice_with_intent_cart(monkeypatch: pytest.MonkeyPatch, feature_on) -> None:
    monkeypatch.setattr(dip, "get_user_slot", AsyncMock(return_value=None))
    monkeypatch.setattr(dip, "count_free_slots", AsyncMock(return_value=2))
    captured = {}

    async def save_cart(user_id, cart_data, ttl=3600):
        captured.update(cart=cart_data, ttl=ttl)
        return True

    create_payment = AsyncMock(return_value={"paymentUrl": "https://pay.example/ip", "amountKopeks": 19_000})
    monkeypatch.setattr(user_cart_service, "save_user_cart", save_cart)
    monkeypatch.setattr(cabinet_module, "_create_topup_payment", create_payment)

    result = await cabinet_module.purchase_dedicated_ip(
        DedicatedIpPurchaseRequest(method="sbp"), db=SimpleNamespace(), user=_user(balance=10_000, days_left=30)
    )

    assert result["paymentUrl"] == "https://pay.example/ip"
    assert captured["cart"]["cart_mode"] == "dedicated_ip"
    assert captured["cart"]["intent"] is True
    assert captured["cart"]["total_price"] == 29_000
    assert captured["cart"]["source"] == "cabinet"
    assert create_payment.await_args.args[2] == "sbp"
    assert create_payment.await_args.args[3] >= 19_000


@pytest.mark.anyio("asyncio")
async def test_buy_ip_rejects_active_slot_and_sold_out(monkeypatch: pytest.MonkeyPatch, feature_on) -> None:
    active = SimpleNamespace(status=DedicatedIpSlot.STATUS_ACTIVE)
    monkeypatch.setattr(dip, "get_user_slot", AsyncMock(return_value=active))
    with pytest.raises(HTTPException) as error:
        await cabinet_module.purchase_dedicated_ip(DedicatedIpPurchaseRequest(), db=SimpleNamespace(), user=_user(balance=99_000))
    assert error.value.status_code == 409

    monkeypatch.setattr(dip, "get_user_slot", AsyncMock(return_value=None))
    monkeypatch.setattr(dip, "count_free_slots", AsyncMock(return_value=0))
    with pytest.raises(HTTPException) as error:
        await cabinet_module.purchase_dedicated_ip(DedicatedIpPurchaseRequest(), db=SimpleNamespace(), user=_user(balance=99_000))
    assert error.value.status_code == 409


@pytest.mark.anyio("asyncio")
async def test_tariff_checkout_adds_ip_to_invoice(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = {}

    async def save_cart(user_id, cart_data, ttl=3600):
        captured.update(cart=cart_data)
        return True

    create_payment = AsyncMock(return_value={"paymentUrl": "https://pay.example/tariff"})
    monkeypatch.setattr(user_cart_service, "save_user_cart", save_cart)
    monkeypatch.setattr(cabinet_module, "_create_topup_payment", create_payment)

    user = _user(balance=0)
    await cabinet_module._create_cabinet_tariff_payment(
        db=SimpleNamespace(),
        user=user,
        plan=SimpleNamespace(id=7, code="plus", display_name="Plus"),
        period_days=90,
        price_kopeks=87_000,
        base_price_kopeks=87_000,
        payment_method="card",
        dedicated_ip_kopeks=87_000,
    )

    assert captured["cart"]["total_price"] == 87_000
    assert captured["cart"]["dedicated_ip"] is True
    assert captured["cart"]["dedicated_ip_kopeks"] == 87_000
    assert create_payment.await_args.args[3] == 174_000
