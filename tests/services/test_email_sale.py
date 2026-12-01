"""Чёрная пятница для юзеров приложения и сайта: цены схемы до EMAIL_SALE_UNTIL."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from app.config import settings
from app.services import email_sale_service
from app.services import price_scheme_service as schemes
from app.services.plan_pricing_service import resolve_pricing_cohort, select_prices_for_cohort
from app.utils import bot_registry
from app.webapi.routes import plans as plans_route

CUTOFF = datetime(2026, 6, 9, 12, 0)
SCHEME_ID = 77
SCHEME_NAME = "email-bf-2026-12-01"
NEW_SOLO = {30: 29_000, 90: 57_000, 180: 89_000, 360: 144_000, 720: 192_000}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(settings, "TARIFFS_NEW_PRICING_CUTOFF", CUTOFF.isoformat())
    monkeypatch.setattr(settings, "EMAIL_SALE_SCHEME", SCHEME_NAME, raising=False)
    monkeypatch.setattr(settings, "EMAIL_SALE_FROM", None, raising=False)
    monkeypatch.setattr(settings, "EMAIL_SALE_UNTIL", "2099-01-01T00:00:00", raising=False)
    bot_registry.clear()
    schemes.set_snapshot_for_tests(
        [
            schemes.SchemeSnapshot(
                id=SCHEME_ID,
                name=SCHEME_NAME,
                trial_days=None,
                enforce_floor=False,
                tariffs={
                    "solo": schemes.SchemeTariff(
                        device_limit=None, prices={360: 86_000, 720: 96_000}
                    )
                },
            )
        ],
        plan_codes={1: "solo"},
        base={"solo": NEW_SOLO},
    )
    try:
        yield
    finally:
        schemes.set_snapshot_for_tests([])
        bot_registry.clear()


def _user(**overrides) -> SimpleNamespace:
    data = dict(
        id=42,
        telegram_id=None,
        email="user@example.com",
        bot_id=None,
        created_at=datetime(2026, 10, 1),
        tariff_pricing_cohort_override=None,
    )
    data.update(overrides)
    return SimpleNamespace(**data)


def _plan() -> SimpleNamespace:
    prices = [
        SimpleNamespace(period_days=days, price_kopeks=price, audience="new")
        for days, price in NEW_SOLO.items()
    ]
    prices += [
        SimpleNamespace(period_days=days, price_kopeks=price * 2, audience="legacy")
        for days, price in NEW_SOLO.items()
    ]
    return SimpleNamespace(
        id=1,
        code="solo",
        display_name="Solo",
        device_limit=1,
        traffic_limit_gb=0,
        traffic_reset_strategy="NO_RESET",
        custom_app_only=False,
        priority_support=False,
        sort_order=1,
        is_active=True,
        description_md=None,
        prices=prices,
    )


def test_email_user_gets_sale_scheme_prices():
    cohort = resolve_pricing_cohort(_user())
    assert cohort == f"scheme:{SCHEME_ID}"
    assert select_prices_for_cohort(_plan(), cohort) == {
        30: 29_000,
        90: 57_000,
        360: 86_000,
        720: 96_000,
    }


def test_telegram_user_keeps_new_prices():
    assert resolve_pricing_cohort(_user(telegram_id=777, bot_id=None)) == "new"


def test_legacy_email_user_is_not_in_sale():
    assert resolve_pricing_cohort(_user(created_at=datetime(2026, 1, 1))) == "legacy"


def test_sale_ends_at_until(monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_SALE_UNTIL", "2026-12-01T21:00:00")
    assert email_sale_service.scheme_cohort(datetime(2026, 12, 1, 20, 59, 59)) == f"scheme:{SCHEME_ID}"
    assert email_sale_service.scheme_cohort(datetime(2026, 12, 1, 21, 0)) is None


def test_missing_scheme_falls_back_to_new():
    schemes.set_snapshot_for_tests([])
    assert resolve_pricing_cohort(_user()) == "new"


def test_empty_setting_turns_sale_off(monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_SALE_SCHEME", "")
    assert resolve_pricing_cohort(_user()) == "new"


@pytest.mark.anyio
async def test_app_plan_items_show_scheme_prices():
    items = await plans_route._build_plan_items([_plan()], f"scheme:{SCHEME_ID}")
    assert {(p.period_days, p.price_kopeks) for p in items[0].prices} == {
        (30, 29_000),
        (90, 57_000),
        (360, 86_000),
        (720, 96_000),
    }


@pytest.mark.anyio
async def test_app_plan_items_for_new_cohort_unchanged():
    items = await plans_route._build_plan_items([_plan()], "new")
    assert [(p.period_days, p.price_kopeks) for p in items[0].prices] == sorted(NEW_SOLO.items())


def test_cabinet_sells_two_years_at_scheme_price():
    from app.services.cabinet_service import _plan_periods

    periods = _plan_periods(_plan(), f"scheme:{SCHEME_ID}")
    assert [(p["months"], p["priceRub"]) for p in periods] == [(1, 290), (3, 570), (12, 860), (24, 960)]


def test_cabinet_purchase_accepts_24_months():
    from app.webapi.schemas.cabinet import PurchaseRequest

    assert PurchaseRequest(plan_id="solo", months=24).months == 24
