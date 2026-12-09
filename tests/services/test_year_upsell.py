"""A/B «год вместо месяца»: группы, экран вместо счёта за месяц, цена года с экрана."""

from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram.enums import ButtonStyle

from app.config import settings
from app.handlers.subscription import tariffs
from app.services import year_upsell_service
from app.utils import bot_registry

pytestmark = pytest.mark.anyio

COPYCAT_ID = 4103
SOLO = SimpleNamespace(id=2, code="solo", display_name="Solo", is_active=True)
LIST_PRICES = {30: 29000, 360: 144000}


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(autouse=True)
def _enabled(monkeypatch):
    monkeypatch.setattr(settings, "YEAR_UPSELL_ENABLED", True, raising=False)
    monkeypatch.setattr(settings, "YEAR_UPSELL_PERCENT", 50, raising=False)


def _user(variant=year_upsell_service.VARIANT_SCREEN, **overrides):
    user = SimpleNamespace(
        id=42,
        telegram_id=777,
        language="ru",
        balance_kopeks=0,
        subscription=None,
        has_had_paid_subscription=False,
        year_upsell_variant=variant,
        bot_id=None,
    )
    for key, value in overrides.items():
        setattr(user, key, value)
    return user


def _callback(data):
    callback = MagicMock()
    callback.data = data
    callback.answer = AsyncMock()
    callback.message = AsyncMock()
    callback.model_copy = lambda update: _callback(update["data"])
    return callback


def _patch_prices(monkeypatch):
    async def resolve(db, user, plan, period_days):
        price = LIST_PRICES[period_days]
        return price, price, None, None, None

    monkeypatch.setattr(tariffs, "get_plan_by_code", AsyncMock(return_value=SOLO))
    monkeypatch.setattr(tariffs, "_resolve_tariff_purchase_price", resolve)
    monkeypatch.setattr(tariffs, "_resolve_active_subscription", AsyncMock(return_value=None))


# ------------------------------------------------------------------ группы


def test_assign_variant_splits_new_users(monkeypatch):
    monkeypatch.setattr(settings, "YEAR_UPSELL_PERCENT", 100, raising=False)
    user = _user(variant=None)
    assert year_upsell_service.assign_variant(user) == year_upsell_service.VARIANT_SCREEN
    assert user.year_upsell_variant == year_upsell_service.VARIANT_SCREEN

    monkeypatch.setattr(settings, "YEAR_UPSELL_PERCENT", 0, raising=False)
    user = _user(variant=None)
    assert year_upsell_service.assign_variant(user) == year_upsell_service.VARIANT_CONTROL


def test_assign_variant_skips_when_disabled_or_copycat(monkeypatch):
    monkeypatch.setattr(settings, "YEAR_UPSELL_ENABLED", False, raising=False)
    user = _user(variant=None)
    assert year_upsell_service.assign_variant(user) is None
    assert user.year_upsell_variant is None

    monkeypatch.setattr(settings, "YEAR_UPSELL_ENABLED", True, raising=False)
    bot_registry.clear()
    bot_registry.register_bot(
        COPYCAT_ID,
        Path("bot_images/shuka.jpg"),
        brand_config={"token": "x", "copycat": True, "name": "Shuka"},
    )
    try:
        user = _user(variant=None, bot_id=COPYCAT_ID)
        assert year_upsell_service.assign_variant(user) is None
        assert user.year_upsell_variant is None
    finally:
        bot_registry.clear()


def test_screen_numbers_are_formatted_like_the_brief():
    assert year_upsell_service.format_rub(99000) == "990"
    assert year_upsell_service.format_rub(144000) == "1 440"
    assert year_upsell_service.per_month_rub(99000) == "83"
    assert year_upsell_service.per_month_rub(129000) == "108"
    assert year_upsell_service.per_month_rub(169000) == "141"


# ------------------------------------------------------------------- экран


async def test_month_tap_shows_year_screen_for_screen_group(monkeypatch):
    _patch_prices(monkeypatch)
    render = AsyncMock()
    log = AsyncMock()
    purchase = AsyncMock()
    monkeypatch.setattr(tariffs, "edit_or_answer_photo", render)
    monkeypatch.setattr(year_upsell_service, "log_event", log)
    monkeypatch.setattr(tariffs, "start_tariff_purchase", purchase)

    user = _user()
    await tariffs.handle_tariff_buy(_callback("tariff_buy:solo:30"), user, AsyncMock(), AsyncMock())

    purchase.assert_not_awaited()
    _, text, keyboard = render.await_args.args[:3]
    assert text == "Год Solo за 990 ₽ вместо 1 440. Это 83 ₽ в месяц вместо 290"
    rows = [(row[0].text, row[0].callback_data, row[0].style) for row in keyboard.inline_keyboard]
    assert rows == [
        ("Взять год за 990 ₽", "yu:year:solo", ButtonStyle.SUCCESS),
        ("Оставить 1 месяц — 290 ₽", "yu:month:solo", None),
        ("⬅️ Назад", "yu:back:solo", None),
    ]
    log.assert_awaited_once()
    assert log.await_args.args[2:] == (year_upsell_service.ACTION_SHOWN, "solo")
    assert log.await_args.kwargs == {
        "month_price_kopeks": 29000,
        "year_price_kopeks": 99000,
        "full_year_price_kopeks": 144000,
    }


@pytest.mark.parametrize(
    "user_kwargs, data",
    [
        ({"variant": year_upsell_service.VARIANT_CONTROL}, "tariff_buy:solo:30"),
        ({"variant": None}, "tariff_buy:solo:30"),
        ({}, "tariff_buy:solo:30:m"),  # «Оставить 1 месяц» — экран не повторяем
        ({}, "tariff_buy:solo:90"),
    ],
)
async def test_no_screen_goes_straight_to_invoice(monkeypatch, user_kwargs, data):
    _patch_prices(monkeypatch)
    render = AsyncMock()
    purchase = AsyncMock()
    monkeypatch.setattr(tariffs, "edit_or_answer_photo", render)
    monkeypatch.setattr(tariffs, "start_tariff_purchase", purchase)

    await tariffs.handle_tariff_buy(_callback(data), _user(**user_kwargs), AsyncMock(), AsyncMock())

    render.assert_not_awaited()
    purchase.assert_awaited_once()


async def test_no_screen_with_active_subscription_or_when_disabled(monkeypatch):
    _patch_prices(monkeypatch)
    purchase = AsyncMock()
    monkeypatch.setattr(tariffs, "edit_or_answer_photo", AsyncMock())
    monkeypatch.setattr(tariffs, "start_tariff_purchase", purchase)
    monkeypatch.setattr(
        tariffs,
        "_resolve_active_subscription",
        AsyncMock(return_value=SimpleNamespace(plan_id=3, end_date=datetime.utcnow() + timedelta(days=9))),
    )
    await tariffs.handle_tariff_buy(_callback("tariff_buy:solo:30"), _user(), AsyncMock(), AsyncMock())

    monkeypatch.setattr(tariffs, "_resolve_active_subscription", AsyncMock(return_value=None))
    monkeypatch.setattr(settings, "YEAR_UPSELL_ENABLED", False, raising=False)
    await tariffs.handle_tariff_buy(_callback("tariff_buy:solo:30"), _user(), AsyncMock(), AsyncMock())

    assert purchase.await_count == 2


@pytest.mark.parametrize(
    "choice, action, target",
    [
        ("year", year_upsell_service.ACTION_YEAR, ("start_tariff_purchase", "tariff_buy:solo:360:yu")),
        ("month", year_upsell_service.ACTION_MONTH, ("start_tariff_purchase", "tariff_buy:solo:30:m")),
        ("back", year_upsell_service.ACTION_BACK, ("show_tariff_periods", "tariff_select:solo")),
    ],
)
async def test_screen_choice_is_logged_and_routed(monkeypatch, choice, action, target):
    _patch_prices(monkeypatch)
    log = AsyncMock()
    handler = AsyncMock()
    monkeypatch.setattr(year_upsell_service, "log_event", log)
    monkeypatch.setattr(tariffs, target[0], handler)

    await tariffs.handle_year_upsell_choice(
        _callback(f"yu:{choice}:solo"), _user(), AsyncMock(), AsyncMock()
    )

    assert log.await_args.args[2:] == (action, "solo")
    assert handler.await_args.args[0].data == target[1]


@pytest.mark.parametrize("choice", ["year", "month", "back"])
async def test_stale_screen_after_test_end_gives_no_discount(monkeypatch, choice):
    _patch_prices(monkeypatch)
    monkeypatch.setattr(settings, "YEAR_UPSELL_ENABLED", False, raising=False)
    log = AsyncMock()
    periods = AsyncMock()
    purchase = AsyncMock()
    monkeypatch.setattr(year_upsell_service, "log_event", log)
    monkeypatch.setattr(tariffs, "show_tariff_periods", periods)
    monkeypatch.setattr(tariffs, "start_tariff_purchase", purchase)

    await tariffs.handle_year_upsell_choice(
        _callback(f"yu:{choice}:solo"), _user(), AsyncMock(), AsyncMock()
    )

    log.assert_not_awaited()
    purchase.assert_not_awaited()
    assert periods.await_args.args[0].data == "tariff_select:solo"


# ------------------------------------------------------- цена года с экрана


def _patch_checkout(monkeypatch):
    _patch_prices(monkeypatch)
    cart = AsyncMock()
    checkout = AsyncMock()
    monkeypatch.setattr(tariffs, "_save_tariff_intent_cart", cart)
    monkeypatch.setattr(tariffs, "_start_tariff_platega_checkout", checkout)
    monkeypatch.setattr(
        tariffs,
        "_dedicated_ip_addon",
        AsyncMock(return_value={"available": False, "selected": False, "price_kopeks": 0}),
    )
    return cart, checkout


async def test_year_from_screen_is_invoiced_at_screen_price(monkeypatch):
    cart, checkout = _patch_checkout(monkeypatch)

    await tariffs.start_tariff_purchase(
        _callback("tariff_buy:solo:360:yu"), _user(), AsyncMock(), AsyncMock()
    )

    kwargs = cart.await_args.kwargs
    assert kwargs["total_price"] == 99000
    assert kwargs["price_override_kopeks"] == 99000
    assert kwargs["offer_type"] == year_upsell_service.OFFER_TYPE
    assert kwargs["year_upsell"] is True
    assert checkout.await_args.kwargs["total_kopeks"] == 99000
    assert checkout.await_args.kwargs["balance_callback"] == "tariff_balance:purchase:solo:360:yu"


@pytest.mark.parametrize(
    "data, user_kwargs",
    [
        ("tariff_buy:solo:360", {}),  # год из списка периодов — по прайсу
        ("tariff_buy:solo:360:yu", {"variant": year_upsell_service.VARIANT_CONTROL}),
    ],
)
async def test_year_outside_screen_keeps_list_price(monkeypatch, data, user_kwargs):
    cart, checkout = _patch_checkout(monkeypatch)

    await tariffs.start_tariff_purchase(_callback(data), _user(**user_kwargs), AsyncMock(), AsyncMock())

    assert cart.await_args.kwargs["total_price"] == 144000
    assert cart.await_args.kwargs["year_upsell"] is False
    assert checkout.await_args.kwargs["balance_callback"] == "tariff_balance:purchase:solo:360"


async def test_balance_payment_keeps_the_screen_tag(monkeypatch):
    purchase = AsyncMock()
    monkeypatch.setattr(tariffs, "start_tariff_purchase", purchase)

    await tariffs.pay_tariff_from_balance(
        _callback("tariff_balance:purchase:solo:360:yu"), _user(), AsyncMock(), AsyncMock()
    )

    assert purchase.await_args.args[0].data == "tariff_buy:solo:360:yu"
    assert purchase.await_args.kwargs == {"pay_from_balance": True}


# ------------------------------------------------- автопокупка после оплаты


def _patch_auto(monkeypatch, user):
    plan = SimpleNamespace(id=2, code="solo", display_name="Solo", is_active=True)
    subscription = MagicMock(id=1, start_date=datetime.utcnow(), end_date=datetime.utcnow())
    transaction = MagicMock(id=9, amount_kopeks=99000, payment_method="platega")
    finalize = AsyncMock(return_value=(subscription, transaction, False))
    record = AsyncMock()

    monkeypatch.setattr("app.database.crud.user.get_user_by_id", AsyncMock(return_value=user))
    monkeypatch.setattr(
        "app.services.plan_pricing_service.get_plan_by_id", AsyncMock(return_value=plan)
    )
    monkeypatch.setattr(
        "app.services.plan_pricing_service.get_plan_price", AsyncMock(return_value=144000)
    )
    monkeypatch.setattr("app.handlers.subscription.tariffs.finalize_tariff_purchase", finalize)
    monkeypatch.setattr(year_upsell_service, "record_purchase", record)
    for name in (
        "record_subscription_purchase_event",
        "clear_subscription_checkout_draft",
    ):
        monkeypatch.setattr(f"app.services.subscription_auto_purchase_service.{name}", AsyncMock())
    monkeypatch.setattr(
        "app.services.subscription_auto_purchase_service.user_cart_service.delete_user_cart",
        AsyncMock(),
    )
    return finalize, record


def _cart(**overrides):
    cart = {
        "cart_mode": "tariff",
        "tariff_op": "purchase",
        "plan_id": 2,
        "plan_code": "solo",
        "period_days": 360,
        "total_price": 99000,
        "offer_type": year_upsell_service.OFFER_TYPE,
        "price_override_kopeks": 99000,
        "year_upsell": True,
    }
    cart.update(overrides)
    return cart


async def test_auto_purchase_charges_screen_price_and_marks_purchase(monkeypatch):
    from app.services.subscription_auto_purchase_service import _auto_tariff_purchase

    user = _user(balance_kopeks=99000)
    finalize, record = _patch_auto(monkeypatch, user)

    assert await _auto_tariff_purchase(MagicMock(), user, _cart()) is True

    assert finalize.await_args.args[3:5] == (360, 99000)
    record.assert_awaited_once()
    assert record.await_args.args[2] == "solo"
    assert record.await_args.kwargs == {"price_kopeks": 99000, "transaction_id": 9}


@pytest.mark.parametrize(
    "user_kwargs, cart_kwargs",
    [
        ({"variant": year_upsell_service.VARIANT_CONTROL}, {}),
        ({}, {"price_override_kopeks": 50000}),
        ({}, {"period_days": 30}),
    ],
)
async def test_auto_purchase_rejects_foreign_screen_price(monkeypatch, user_kwargs, cart_kwargs):
    from app.services.subscription_auto_purchase_service import _auto_tariff_purchase

    user = _user(balance_kopeks=99000, **user_kwargs)
    finalize, record = _patch_auto(monkeypatch, user)

    assert await _auto_tariff_purchase(MagicMock(), user, _cart(**cart_kwargs)) is False
    finalize.assert_not_awaited()
    record.assert_not_awaited()


def test_paid_invoice_for_other_selection_drops_screen_price():
    from app.services.subscription_auto_purchase_service import _cart_from_paid_invoice

    cart = _cart()
    snapshot = {"cart_mode": "tariff", "tariff_op": "purchase", "plan_id": 2, "period_days": 30}

    result = _cart_from_paid_invoice(cart, snapshot)

    assert result["period_days"] == 30
    assert "year_upsell" not in result
    assert "price_override_kopeks" not in result


def _invoice_snapshot(**overrides):
    snapshot = {
        "kind": "cart_composition",
        "cart_mode": "tariff",
        "tariff_op": "purchase",
        "plan_id": 2,
        "period_days": 360,
        "dedicated_ip": False,
        "year_upsell": False,
        "price_override_kopeks": None,
    }
    snapshot.update(overrides)
    return snapshot


def test_paid_screen_invoice_keeps_screen_price_after_list_year_invoice():
    from app.services.subscription_auto_purchase_service import _cart_from_paid_invoice

    list_year_cart = {key: value for key, value in _cart(total_price=144000).items()
                      if key not in ("offer_type", "price_override_kopeks", "year_upsell")}
    snapshot = _invoice_snapshot(year_upsell=True, price_override_kopeks=99000)

    result = _cart_from_paid_invoice(list_year_cart, snapshot)

    assert result["offer_type"] == year_upsell_service.OFFER_TYPE
    assert result["price_override_kopeks"] == 99000
    assert result["year_upsell"] is True


def test_paid_list_year_invoice_does_not_get_screen_price():
    from app.services.subscription_auto_purchase_service import _cart_from_paid_invoice

    result = _cart_from_paid_invoice(_cart(), _invoice_snapshot())

    assert "year_upsell" not in result
    assert "price_override_kopeks" not in result
    assert "offer_type" not in result


def test_invoice_snapshot_records_screen_price():
    from app.services.tariff_partial_payment_service import _composition_snapshot

    snapshot = _composition_snapshot(42, dict(_cart(), dedicated_ip=False), 99000)
    assert snapshot["year_upsell"] is True
    assert snapshot["price_override_kopeks"] == 99000

    plain = _composition_snapshot(42, {"cart_mode": "tariff", "plan_id": 2, "period_days": 360}, 144000)
    assert plain["year_upsell"] is False
    assert plain["price_override_kopeks"] is None
