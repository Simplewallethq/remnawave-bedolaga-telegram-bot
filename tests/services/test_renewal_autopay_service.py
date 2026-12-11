"""A/B «автоплатеж Platega на продлении» (Trello #159) на настоящей SQLite-сессии."""

from __future__ import annotations

import sys
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, List

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from app.config import settings  # noqa: E402
from app.database.models import (  # noqa: E402
    Base,
    PlategaPayment,
    PlategaSubscription,
    RenewalAutopayEvent,
    SubscriptionPlan,
    User,
)
from app.services import renewal_autopay_service as svc  # noqa: E402


def _aiosqlite_available() -> bool:
    module = sys.modules.get("aiosqlite")
    return module is not None and hasattr(module, "DatabaseError")


pytestmark = pytest.mark.skipif(
    not _aiosqlite_available(), reason="настоящий aiosqlite недоступен"
)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeBot:
    def __init__(self) -> None:
        self.sent: List[dict] = []

    async def send_message(self, chat_id, text, reply_markup=None, parse_mode=None):
        self.sent.append({"chat_id": chat_id, "text": text, "markup": reply_markup})


class FakePaymentService:
    def __init__(self, maker) -> None:
        self.maker = maker
        self.cancelled: List[int] = []
        self.created: List[dict] = []

    async def cancel_platega_subscription(self, db, *, subscription_id, user_id):
        sub = await db.get(PlategaSubscription, subscription_id)
        sub.status = "SUBSCRIPTION_CANCELLED"
        sub.active_user_id = None
        await db.commit()
        self.cancelled.append(subscription_id)
        return {"subscription": sub, "already_cancelled": False}

    async def create_platega_subscription(self, db, **kwargs):
        self.created.append(kwargs)
        sub = PlategaSubscription(
            user_id=kwargs["user_id"],
            active_user_id=kwargs["user_id"],
            platega_subscription_id=f"sub-{len(self.created)}",
            amount_kopeks=kwargs["amount_kopeks"],
            currency="RUB",
            status="PENDING",
            redirect_url="https://pay.example/sub",
            created_at=datetime.utcnow(),
            **kwargs["extra_fields"],
        )
        db.add(sub)
        await db.commit()
        return {"subscription": sub, "redirect_url": sub.redirect_url, "already_exists": False}


@pytest.fixture
async def env(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(svc, "_session_factory", lambda: maker())
    monkeypatch.setattr(svc, "_is_leto", lambda user: True)
    monkeypatch.setattr(settings, "RENEWAL_AUTOPAY_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "RENEWAL_AUTOPAY_PERCENT", 100, raising=False)
    monkeypatch.setattr(type(settings), "is_platega_enabled", lambda self: True)
    monkeypatch.setattr(settings, "PLATEGA_MIN_AMOUNT_KOPEKS", 10000, raising=False)
    monkeypatch.setattr(settings, "PLATEGA_MAX_AMOUNT_KOPEKS", 10000000, raising=False)
    payments = FakePaymentService(maker)
    monkeypatch.setattr(svc, "_payment_service", lambda bot=None: payments)
    bot = FakeBot()
    async with maker() as db:
        plan = SubscriptionPlan(code="solo", display_name="Solo")
        user = User(telegram_id=1001, referral_code="r1")
        db.add_all([plan, user])
        await db.commit()
    yield SimpleNamespace(maker=maker, payments=payments, bot=bot, plan=plan, user=user)
    await engine.dispose()


async def _events(maker) -> List[RenewalAutopayEvent]:
    async with maker() as db:
        return list((await db.execute(select(RenewalAutopayEvent).order_by(RenewalAutopayEvent.id))).scalars())


def test_price_table_covers_both_cohorts() -> None:
    assert svc.autopay_price_kopeks("solo", 30, 29000) == 27000
    assert svc.autopay_price_kopeks("Solo", 90, 57000) == 53000
    assert svc.autopay_price_kopeks("solo", 30, 22000) == 20000
    assert svc.autopay_price_kopeks("pro", 90, 108000) == 100000
    # Цена не прайсовая (оффер) или срок вне теста — без автоплатежа.
    assert svc.autopay_price_kopeks("solo", 30, 19000) is None
    assert svc.autopay_price_kopeks("solo", 360, 99000) is None


@pytest.mark.anyio
async def test_offer_assigns_sticky_variant_and_respects_eligibility(env) -> None:
    async with env.maker() as db:
        user = await db.get(User, env.user.id)
        offer = await svc.build_checkout_offer(
            db, user, plan=env.plan, period_days=30, price_kopeks=29000,
            base_price_kopeks=29000, ip_kopeks=29000,
        )
        assert offer["variant"] == svc.VARIANT_AUTOPAY
        assert offer["amount_kopeks"] == 27000 + 29000
        assert offer["one_time_kopeks"] == 29000 + 29000
        assert offer["discount_kopeks"] == 2000
        assert offer["callback"] == f"rnap:{env.plan.id}:30"

        # Оффер на счёте (цена не прайсовая) и год — вне теста.
        assert await svc.build_checkout_offer(
            db, user, plan=env.plan, period_days=30, price_kopeks=19000, base_price_kopeks=29000,
        ) is None
        assert await svc.build_checkout_offer(
            db, user, plan=env.plan, period_days=360, price_kopeks=99000, base_price_kopeks=99000,
        ) is None

    async with env.maker() as db:
        assert (await db.get(User, env.user.id)).renewal_autopay_variant == svc.VARIANT_AUTOPAY


@pytest.mark.anyio
async def test_no_offer_when_platega_recurring_already_active(env) -> None:
    async with env.maker() as db:
        db.add(PlategaSubscription(
            user_id=env.user.id, active_user_id=env.user.id, platega_subscription_id="old",
            amount_kopeks=10000, currency="RUB", status="SUBSCRIPTION_ACTIVATED",
        ))
        await db.commit()
        user = await db.get(User, env.user.id)
        assert await svc.build_checkout_offer(
            db, user, plan=env.plan, period_days=30, price_kopeks=29000, base_price_kopeks=29000,
        ) is None


@pytest.mark.anyio
async def test_link_is_reused_while_fresh_and_stale_pending_is_replaced(env) -> None:
    async with env.maker() as db:
        user = await db.get(User, env.user.id)
        offer = await svc.build_checkout_offer(
            db, user, plan=env.plan, period_days=90, price_kopeks=57000, base_price_kopeks=57000,
        )
        first = await svc.create_autopay_link(db, user, offer)
        assert first["url"] and not first["reused"]
        created = env.payments.created[0]
        assert created["interval_count"] == 3
        assert created["amount_kopeks"] == 53000
        assert created["extra_fields"]["purpose"] == svc.PURPOSE

        again = await svc.create_autopay_link(db, user, offer)
        assert again["reused"] is True
        assert len(env.payments.created) == 1

        # Ссылка протухла — старую заготовку снимаем и создаём новую.
        first["subscription"].created_at = datetime.utcnow() - timedelta(minutes=40)
        await db.commit()
        third = await svc.create_autopay_link(db, user, offer)
        assert third["reused"] is False
        assert env.payments.cancelled == [first["subscription"].id]
        assert len(env.payments.created) == 2


async def _active_autopay(maker, user_id, plan_id, *, period_days=30, ip_kopeks=0, next_charge_at=None):
    async with maker() as db:
        sub = PlategaSubscription(
            user_id=user_id, active_user_id=user_id, platega_subscription_id=f"s-{period_days}-{ip_kopeks}",
            amount_kopeks=27000 + ip_kopeks, currency="RUB", status="SUBSCRIPTION_ACTIVATED",
            purpose=svc.PURPOSE, plan_id=plan_id, period_days=period_days,
            tariff_price_kopeks=27000, dedicated_ip_kopeks=ip_kopeks, base_price_kopeks=29000,
            next_charge_at=next_charge_at,
        )
        db.add(sub)
        await db.commit()
        return sub


@pytest.mark.anyio
async def test_locked_price_only_for_matching_subscription(env) -> None:
    sub = await _active_autopay(env.maker, env.user.id, env.plan.id)
    async with env.maker() as db:
        cart = {"renewal_autopay_subscription_id": sub.id, "plan_id": env.plan.id, "period_days": 30}
        assert await svc.locked_price(db, cart) == 27000
        assert await svc.locked_price(db, {**cart, "period_days": 90}) is None
        assert await svc.locked_price(db, {**cart, "renewal_autopay_subscription_id": 0}) is None


@pytest.mark.anyio
async def test_changed_period_disables_autopay_and_offers_reconnect(env, monkeypatch) -> None:
    sub = await _active_autopay(env.maker, env.user.id, env.plan.id)
    async with env.maker() as db:
        (await db.get(User, env.user.id)).renewal_autopay_variant = svc.VARIANT_AUTOPAY
        await db.commit()

    # Своё же продление (тот же тариф и срок) ничего не трогает.
    await svc.check_composition(env.user.id, plan_id=env.plan.id, period_days=30, bot=env.bot)
    assert env.payments.cancelled == []

    await svc.check_composition(env.user.id, plan_id=env.plan.id, period_days=90, bot=env.bot)
    assert env.payments.cancelled == [sub.id]
    assert "отключён" in env.bot.sent[0]["text"]
    button = env.bot.sent[0]["markup"].inline_keyboard[0][0]
    assert button.callback_data == f"tariff_renew:{env.plan.id}:90"
    assert [e.action for e in await _events(env.maker)] == [svc.ACTION_DISABLED]


@pytest.mark.anyio
async def test_ip_change_disables_autopay(env, monkeypatch) -> None:
    sub = await _active_autopay(env.maker, env.user.id, env.plan.id, ip_kopeks=0)

    async def ip_renews(db, user_id):
        return True

    monkeypatch.setattr(svc, "_ip_renews", ip_renews)
    await svc.check_composition(env.user.id, check_ip=True, bot=env.bot)
    assert env.payments.cancelled == [sub.id]


@pytest.mark.anyio
async def test_reminders_day_before_for_month_and_three_days_for_quarter(env) -> None:
    now = datetime(2026, 12, 12, 12, 0)
    month = await _active_autopay(
        env.maker, env.user.id, env.plan.id, period_days=30, next_charge_at=now + timedelta(hours=20)
    )
    async with env.maker() as db:
        other = User(telegram_id=1002, referral_code="r2")
        db.add(other)
        await db.commit()
    quarter = await _active_autopay(
        env.maker, other.id, env.plan.id, period_days=90, next_charge_at=now + timedelta(hours=60)
    )

    assert await svc.send_due_reminders(env.bot, now=now) == 2
    texts = sorted(m["text"] for m in env.bot.sent)
    assert texts[0].startswith("Завтра") and texts[1].startswith("Через 3 дня")
    # Повторный проход не шлёт те же напоминания.
    assert await svc.send_due_reminders(env.bot, now=now + timedelta(minutes=15)) == 0
    # За день до списания квартала — второе напоминание.
    assert await svc.send_due_reminders(env.bot, now=now + timedelta(hours=40)) == 1
    async with env.maker() as db:
        assert (await db.get(PlategaSubscription, month.id)).reminder_near_for == month.next_charge_at
        stored = await db.get(PlategaSubscription, quarter.id)
        assert stored.reminder_far_for == quarter.next_charge_at
        assert stored.reminder_near_for == quarter.next_charge_at


@pytest.mark.anyio
async def test_failed_first_payment_is_silent_and_later_failure_notifies(env, monkeypatch) -> None:
    monkeypatch.setattr(svc, "_default_bot", env.bot)
    sub = await _active_autopay(env.maker, env.user.id, env.plan.id)
    async with env.maker() as db:
        stored = await db.get(PlategaSubscription, sub.id)
        await svc.handle_failed_charge(db, stored)
        assert env.bot.sent == []
        db.add(PlategaPayment(
            user_id=env.user.id, subscription_id=sub.id, platega_transaction_id="t1",
            correlation_id="c1", amount_kopeks=27000, currency="RUB", payment_method_code=6,
            status="CONFIRMED", is_paid=True,
        ))
        await db.commit()
        await svc.handle_failed_charge(db, stored)
    assert len(env.bot.sent) == 1
    assert env.bot.sent[0]["markup"].inline_keyboard[0][0].callback_data == svc.RENEW_CALLBACK
    assert [e.action for e in await _events(env.maker)] == [
        svc.ACTION_CONNECT_FAILED,
        svc.ACTION_CHARGE_FAILED,
    ]


@pytest.mark.anyio
async def test_paid_charge_renews_at_locked_price(env, monkeypatch) -> None:
    sub = await _active_autopay(env.maker, env.user.id, env.plan.id)
    carts: List[dict] = []

    async def fake_purchase(db, user, cart_data, *, bot=None):
        carts.append(cart_data)
        return True

    import app.services.subscription_auto_purchase_service as auto_purchase

    monkeypatch.setattr(auto_purchase, "_auto_tariff_purchase", fake_purchase)
    async with env.maker() as db:
        payment = PlategaPayment(
            user_id=env.user.id, subscription_id=sub.id, platega_transaction_id="t1",
            correlation_id="c1", amount_kopeks=27000, currency="RUB", payment_method_code=6,
            status="CONFIRMED", is_paid=True,
        )
        db.add(payment)
        await db.commit()
        user = await db.get(User, env.user.id)
        assert await svc.handle_paid_charge(db, user, payment, bot=env.bot) is True

    assert carts[0]["tariff_op"] == "renew"
    assert carts[0]["offer_type"] == svc.OFFER_TYPE
    assert carts[0]["price_override_kopeks"] == 27000
    assert "dedicated_ip" not in carts[0]
    assert env.bot.sent[0]["text"].startswith("✅ Автоплатеж подключён")
    assert [e.action for e in await _events(env.maker)] == [svc.ACTION_CONNECTED]


@pytest.mark.anyio
async def test_old_balance_autopay_charge_is_not_handled(env) -> None:
    async with env.maker() as db:
        sub = PlategaSubscription(
            user_id=env.user.id, platega_subscription_id="legacy", amount_kopeks=10000,
            currency="RUB", status="SUBSCRIPTION_ACTIVATED",
        )
        db.add(sub)
        await db.commit()
        payment = SimpleNamespace(subscription_id=sub.id, id=1, amount_kopeks=10000)
        user = await db.get(User, env.user.id)
        assert await svc.handle_paid_charge(db, user, payment, bot=env.bot) is False


def test_checkout_texts() -> None:
    from app.localization.texts import get_texts

    texts = get_texts("ru")
    offer = {
        "amount_kopeks": 27000, "one_time_kopeks": 29000, "discount_kopeks": 2000, "period_days": 30,
    }
    assert svc.pay_once_button_text(texts, 29000) == "Оплатить разово – 290 ₽"
    assert svc.autopay_button_text(texts, offer) == "Автоплатеж – 270 ₽ (−20 ₽)"
    note = svc.checkout_note(texts, offer)
    assert note.splitlines() == [
        "С автоплатежом дешевле: 270 ₽ вместо 290 ₽, цена закреплена.",
        "Списание раз в месяц по СБП, за день предупредим.",
        "Отключить: Управление подпиской → Автоплатеж.",
    ]
    quarter = svc.checkout_note(texts, {**offer, "period_days": 90})
    assert "раз в 3 месяца по СБП, предупредим за 3 дня и за день" in quarter


def test_router_prefers_platega_ignoring_weight(monkeypatch) -> None:
    from app.services.payment_gateway_router import payment_gateway_router

    monkeypatch.setattr(type(settings), "is_platega_universal_enabled", lambda self: True)
    assert payment_gateway_router._preferred_usable("platega", 29000) is True
    assert payment_gateway_router._preferred_usable("wata", 29000) is False
    monkeypatch.setattr(type(settings), "is_platega_universal_enabled", lambda self: False)
    assert payment_gateway_router._preferred_usable("platega", 29000) is False
