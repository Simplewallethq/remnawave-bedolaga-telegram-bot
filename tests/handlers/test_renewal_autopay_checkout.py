"""Счёт продления в A/B автоплатежа: две кнопки у группы autopay, обычный счёт у control."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, List
from unittest.mock import AsyncMock

import pytest

from app.handlers.balance import auto
from app.services import renewal_autopay_service
from app.services.payment_gateway_router import RoutedInvoice


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeState:
    def __init__(self, data: dict) -> None:
        self.data = dict(data)

    async def get_data(self) -> dict:
        return dict(self.data)

    async def update_data(self, **kwargs: Any) -> None:
        self.data.update(kwargs)

    async def clear(self) -> None:
        self.data = {}


class FakeMessage:
    def __init__(self) -> None:
        self.answers: List[dict] = []
        self.chat = SimpleNamespace(id=5)
        self.bot = SimpleNamespace(delete_message=AsyncMock())

    async def delete(self) -> None:
        return None

    async def answer(self, text, reply_markup=None, parse_mode=None):
        self.answers.append({"text": text, "markup": reply_markup})
        return SimpleNamespace(chat=self.chat, message_id=77)

    async def answer_photo(self, photo, caption=None, reply_markup=None, parse_mode=None):
        return await self.answer(caption, reply_markup=reply_markup)


def _offer(variant: str) -> dict:
    return {
        "variant": variant,
        "plan_id": 2,
        "plan_code": "solo",
        "plan_name": "Solo",
        "period_days": 30,
        "price_kopeks": 29000,
        "autopay_price_kopeks": 27000,
        "ip_kopeks": 0,
        "amount_kopeks": 27000,
        "one_time_kopeks": 29000,
        "discount_kopeks": 2000,
        "callback": "rnap:2:30",
    }


async def _render(monkeypatch, offer: dict, gateway: str = "platega") -> tuple:
    events: List[tuple] = []

    async def log_event(user, action, **kwargs):
        events.append((action, kwargs.get("variant"), kwargs.get("details")))

    monkeypatch.setattr(renewal_autopay_service, "log_event", log_event)
    monkeypatch.setattr(auto.payment_gateway_router, "attach_invoice_message", AsyncMock())
    monkeypatch.setattr(auto.os.path, "exists", lambda path: False)
    state = FakeState(
        {
            "invoice_back_callback": "subscription_renew_current",
            "tariff_checkout_summary": {
                "total_kopeks": 29000,
                "balance_kopeks": 0,
                "missing_kopeks": 29000,
                "balance_callback": None,
                "renewal_autopay": offer,
            },
        }
    )
    message = FakeMessage()
    routed = RoutedInvoice(
        gateway=gateway,
        requested_gateway=gateway,
        payment_url="https://pay.example/once",
        local_payment_id=1,
        external_id="x",
        check_callback="check_x",
        amount_kopeks=29000,
    )
    user = SimpleNamespace(id=1, language="ru", telegram_id=10)
    await auto._render_invoice(
        message,
        AsyncMock(),
        user,
        state,
        state_data=await state.get_data(),
        routed=routed,
        amount_kopeks=29000,
    )
    return message.answers[0], events


@pytest.mark.anyio
async def test_autopay_group_sees_two_buttons_and_note(monkeypatch) -> None:
    answer, events = await _render(monkeypatch, _offer("autopay"))
    rows = answer["markup"].inline_keyboard
    assert rows[0][0].text == "Оплатить разово – 290 ₽"
    assert rows[0][0].url == "https://pay.example/once"
    assert rows[1][0].text == "Автоплатеж – 270 ₽ (−20 ₽)"
    assert rows[1][0].callback_data == "rnap:2:30"
    assert answer["text"].rstrip().endswith("Отключить: Управление подпиской → Автоплатеж.")
    assert "С автоплатежом дешевле: 270 ₽ вместо 290 ₽, цена закреплена." in answer["text"]
    assert events == [("shown", "autopay", {"gateway": "platega", "button": True, "invoice_kopeks": 29000})]


@pytest.mark.anyio
async def test_control_group_sees_usual_invoice(monkeypatch) -> None:
    answer, events = await _render(monkeypatch, _offer("control"))
    rows = answer["markup"].inline_keyboard
    assert rows[0][0].text.endswith("Оплатить – 290 ₽")
    assert all("rnap:" not in (button.callback_data or "") for row in rows for button in row)
    assert "автоплатеж" not in answer["text"].lower()
    assert events[0][:2] == ("shown", "control")


@pytest.mark.anyio
async def test_no_autopay_button_when_invoice_fell_back_from_platega(monkeypatch) -> None:
    answer, events = await _render(monkeypatch, _offer("autopay"), gateway="wata")
    rows = answer["markup"].inline_keyboard
    assert all("rnap:" not in (button.callback_data or "") for row in rows for button in row)
    assert events[0][2]["button"] is False
