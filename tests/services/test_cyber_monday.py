"""Кибер-понедельник: 3 месяца = 6 для юзеров без платной подписки в Лето и копикетах."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Dict, List

import pytest

from app.config import settings
from app.keyboards import inline
from app.services import cyber_monday_service as cm
from app.utils import bot_registry
import app.handlers.subscription.tariffs as tariffs_module

PRIMARY_BOT_ID = 123456
COPYCAT_BOT_ID = 3001
NOW = datetime(2026, 11, 30, 12, 0)
UNTIL = "2026-11-30T20:59:00"
CUTOFF = datetime(2026, 6, 9, 12, 0)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(bot_registry, "_primary_bot_id", lambda: PRIMARY_BOT_ID)
    monkeypatch.setattr(settings, "TARIFFS_NEW_PRICING_CUTOFF", CUTOFF.isoformat())
    monkeypatch.setattr(settings, "CYBER_MONDAY_FROM", None, raising=False)
    monkeypatch.setattr(settings, "CYBER_MONDAY_UNTIL", UNTIL, raising=False)
    bot_registry.clear()
    bot_registry.register_bot(
        COPYCAT_BOT_ID,
        Path("shuka.jpg"),
        brand_config={"token": "s", "copycat": True, "name": "Shuka"},
    )
    try:
        yield
    finally:
        bot_registry.clear()


def _user(**overrides) -> SimpleNamespace:
    data = dict(
        id=42,
        telegram_id=777,
        bot_id=PRIMARY_BOT_ID,
        created_at=datetime(2026, 10, 1),
        tariff_pricing_cohort_override=None,
        language="ru",
        balance_kopeks=57_000,
        has_made_first_topup=False,
        has_had_paid_subscription=False,
        subscription=None,
    )
    data.update(overrides)
    return SimpleNamespace(**data)


def _sub(**overrides) -> SimpleNamespace:
    data = dict(
        status="active",
        end_date=NOW + timedelta(days=10),
        is_trial=False,
        is_paid_trial=False,
        is_partner=False,
        plan_period_days=30,
    )
    data.update(overrides)
    return SimpleNamespace(**data)


def test_window_closes_at_2359_msk():
    assert cm.is_running(NOW)
    assert cm.is_running(datetime(2026, 11, 30, 20, 58, 59))
    assert not cm.is_running(datetime(2026, 11, 30, 20, 59, 0))


def test_empty_until_turns_it_off(monkeypatch):
    monkeypatch.setattr(settings, "CYBER_MONDAY_UNTIL", "", raising=False)
    assert not cm.is_running(NOW)


@pytest.mark.parametrize(
    "subscription",
    [
        None,
        _sub(is_trial=True),
        _sub(is_paid_trial=True),
        _sub(status="expired", end_date=NOW - timedelta(days=3)),
        _sub(is_trial=True, status="expired", end_date=NOW - timedelta(days=3)),
    ],
)
def test_segment_takes_lapsed_and_never_paid(subscription):
    assert cm.in_segment(_user(), subscription, NOW)


@pytest.mark.parametrize(
    "subscription",
    [
        _sub(plan_period_days=30),  # на месяце — им уходила Чёрная пятница
        _sub(plan_period_days=90),
        _sub(plan_period_days=360, end_date=NOW + timedelta(days=360)),  # купил в ЧП
        _sub(is_partner=True, status="expired", end_date=NOW - timedelta(days=1)),
    ],
)
def test_segment_skips_active_payers_and_partners(subscription):
    assert not cm.in_segment(_user(), subscription, NOW)


def test_segment_is_leto_new_cohort_and_copycats_with_telegram_only():
    assert cm.in_segment(_user(bot_id=None, auth_source="telegram"), None, NOW)
    assert cm.in_segment(_user(bot_id=COPYCAT_BOT_ID), None, NOW)
    # Старый юзер копикета — у копикетов когорты legacy нет.
    assert cm.in_segment(_user(bot_id=COPYCAT_BOT_ID, created_at=datetime(2026, 1, 1)), None, NOW)
    assert not cm.in_segment(_user(created_at=datetime(2026, 1, 1)), None, NOW)  # legacy Лето
    assert not cm.in_segment(_user(telegram_id=None), None, NOW)
    assert not cm.in_segment(
        _user(bot_id=COPYCAT_BOT_ID), _sub(plan_period_days=30), NOW
    )


def test_bonus_only_for_three_months_in_window():
    user = _user()
    assert cm.bonus_days(user, None, 90, NOW) == 90
    assert cm.bonus_days(user, None, 30, NOW) == 0
    assert cm.bonus_days(user, None, 360, NOW) == 0
    # Счёт выставлен до полуночи, оплачен после — без подарка.
    assert cm.bonus_days(user, None, 90, datetime(2026, 11, 30, 21, 0)) == 0


def _texts(keyboard) -> List[str]:
    return [button.text for row in keyboard.inline_keyboard for button in row]


def test_gift_button_replaces_three_months_and_hides_six():
    prices = {30: 29_000, 90: 57_000, 180: 89_000, 360: 144_000}
    plain = _texts(inline.get_tariff_periods_keyboard("solo", prices, language="ru"))
    assert any(text.startswith("3 мес — 570₽") for text in plain)

    gifted = _texts(
        inline.get_tariff_periods_keyboard("solo", prices, language="ru", gift_period_days=90)
    )
    assert "3+3 мес 🎁 — 570₽" in gifted
    assert not any(text.startswith("3 мес") or text.startswith("6 мес") for text in gifted)
    assert any(text.startswith("1 мес") for text in gifted)

    renew = _texts(
        inline.get_renew_periods_keyboard(2, prices, language="ru", gift_period_days=90)
    )
    assert "3+3 мес 🎁 — 570₽" in renew


# ------------------------------------------------------------- finalize


class _Db:
    def __init__(self, existing: Any = None) -> None:
        self.existing = existing
        self.added: List[Any] = []

    async def execute(self, statement: Any) -> Any:
        return SimpleNamespace(scalar_one_or_none=lambda: self.existing)

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None

    async def rollback(self) -> None:
        return None

    async def refresh(self, *_: Any, **__: Any) -> None:
        return None


def _patch_purchase(monkeypatch) -> Dict[str, Any]:
    calls: Dict[str, Any] = {}

    async def fake_subtract(db, user, amount, **kwargs):
        calls["subtract_description"] = kwargs.get("description")
        user.balance_kopeks -= amount
        return True

    async def fake_squads(db):
        return ["squad-1"]

    async def fake_transaction(db, **kwargs):
        calls["transaction"] = kwargs
        return SimpleNamespace(id=777, **kwargs)

    async def fake_rays(*_, **__):
        return None

    class FakeSubscriptionService:
        async def create_remnawave_user(self, db, subscription):
            return None

    monkeypatch.setattr(tariffs_module, "subtract_user_balance", fake_subtract)
    monkeypatch.setattr(tariffs_module, "_all_active_server_uuids", fake_squads)
    monkeypatch.setattr(tariffs_module, "create_transaction", fake_transaction)
    monkeypatch.setattr(tariffs_module, "SubscriptionService", FakeSubscriptionService)
    monkeypatch.setattr(tariffs_module, "plan_device_limit", lambda plan, cohort: plan.device_limit)
    monkeypatch.setattr(
        "app.services.rays_service.award_rays_for_referral_purchase", fake_rays, raising=False
    )
    monkeypatch.setattr(settings, "DEFAULT_AUTOPAY_DAYS_BEFORE", 1, raising=False)
    return calls


def _plan() -> SimpleNamespace:
    return SimpleNamespace(id=2, code="solo", display_name="Solo", traffic_limit_gb=0, device_limit=1)


def _freeze_now(monkeypatch, now: datetime) -> None:
    real_is_running = cm.is_running
    monkeypatch.setattr(cm, "is_running", lambda now_=None: real_is_running(now))


@pytest.mark.anyio
async def test_purchase_in_segment_gets_six_months_and_mark(monkeypatch):
    calls = _patch_purchase(monkeypatch)
    _freeze_now(monkeypatch, NOW)
    trial = _sub(is_trial=True, end_date=datetime.utcnow() + timedelta(days=2))

    started = datetime.utcnow()
    result = await tariffs_module.finalize_tariff_purchase(_Db(trial), _user(), _plan(), 90, 57_000)
    subscription, transaction, _ = result

    assert subscription.plan_period_days == 90  # рекуррент дальше — по 3 месяца
    assert timedelta(days=179, hours=23) <= subscription.end_date - started <= timedelta(days=180, seconds=5)
    assert transaction.description == "Подписка Solo на 3 мес + 3 мес в подарок (Кибер-понедельник)"
    assert calls["subtract_description"] == transaction.description
    assert cm.is_gift_transaction(transaction)
    assert "Подписка действует до" in tariffs_module._cyber_monday_success_note(transaction, subscription)


@pytest.mark.anyio
async def test_purchase_after_window_is_plain_three_months(monkeypatch):
    _patch_purchase(monkeypatch)
    _freeze_now(monkeypatch, datetime(2026, 11, 30, 21, 0))

    started = datetime.utcnow()
    subscription, transaction, _ = await tariffs_module.finalize_tariff_purchase(
        _Db(), _user(), _plan(), 90, 57_000
    )
    assert subscription.end_date - started <= timedelta(days=90, seconds=5)
    assert not cm.is_gift_transaction(transaction)
    assert tariffs_module._cyber_monday_success_note(transaction, subscription) == ""


@pytest.mark.anyio
async def test_purchase_by_copycat_user_gets_gift(monkeypatch):
    _patch_purchase(monkeypatch)
    _freeze_now(monkeypatch, NOW)

    started = datetime.utcnow()
    subscription, transaction, _ = await tariffs_module.finalize_tariff_purchase(
        _Db(), _user(bot_id=COPYCAT_BOT_ID), _plan(), 90, 74_000
    )
    assert subscription.end_date - started >= timedelta(days=179, hours=23)
    assert cm.is_gift_transaction(transaction)


@pytest.mark.anyio
async def test_purchase_by_legacy_leto_user_has_no_gift(monkeypatch):
    _patch_purchase(monkeypatch)
    _freeze_now(monkeypatch, NOW)

    started = datetime.utcnow()
    subscription, transaction, _ = await tariffs_module.finalize_tariff_purchase(
        _Db(), _user(created_at=datetime(2026, 1, 1)), _plan(), 90, 60_000
    )
    assert subscription.end_date - started <= timedelta(days=90, seconds=5)
    assert not cm.is_gift_transaction(transaction)


@pytest.mark.anyio
async def test_renewal_of_expired_subscription_gets_gift(monkeypatch):
    _patch_purchase(monkeypatch)
    _freeze_now(monkeypatch, NOW)

    class Sub:
        def __init__(self) -> None:
            self.status = "expired"
            self.end_date = datetime.utcnow() - timedelta(days=5)
            self.is_trial = False
            self.is_paid_trial = False
            self.is_partner = False
            self.plan_period_days = 30

        def extend_subscription(self, days: int) -> None:
            self.extended = days

    sub = Sub()
    _, transaction, _ = await tariffs_module.finalize_tariff_renewal(
        _Db(), _user(), sub, _plan(), 90, 57_000
    )
    assert sub.extended == 180
    assert sub.plan_period_days == 90
    assert transaction.description.endswith("(Кибер-понедельник)")


@pytest.mark.anyio
async def test_renewal_of_active_paid_subscription_has_no_gift(monkeypatch):
    _patch_purchase(monkeypatch)
    _freeze_now(monkeypatch, NOW)

    class Sub:
        def __init__(self) -> None:
            self.status = "active"
            self.end_date = datetime.utcnow() + timedelta(days=5)
            self.is_trial = False
            self.is_paid_trial = False
            self.is_partner = False
            self.plan_period_days = 30

        def extend_subscription(self, days: int) -> None:
            self.extended = days

    sub = Sub()
    _, transaction, _ = await tariffs_module.finalize_tariff_renewal(
        _Db(), _user(), sub, _plan(), 90, 57_000
    )
    assert sub.extended == 90
    assert not cm.is_gift_transaction(transaction)
