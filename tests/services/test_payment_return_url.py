"""Счёт зеркала или копикета возвращает пользователя в свой бот, а не в основной."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
import sys
from types import SimpleNamespace
from typing import Any, Dict
from unittest.mock import AsyncMock

import pytest

ROOT_DIR = Path(__file__).resolve().parents[2]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

import app.services.payment.wata as wata_mixin_module  # noqa: E402
import app.services.payment_service as payment_service_module  # noqa: E402
from app.config import settings  # noqa: E402
from app.services.payment.return_url import invoice_bot_return_url  # noqa: E402
from app.services.payment_service import PaymentService  # noqa: E402
from app.utils import bot_registry  # noqa: E402

PRIMARY_BOT_ID = 1000
COPYCAT_BOT_ID = 2000


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeBot:
    def __init__(self, username: str | None, *, fail: bool = False) -> None:
        self.username = username
        self.fail = fail
        self.me_calls = 0

    async def me(self) -> SimpleNamespace:
        self.me_calls += 1
        if self.fail:
            raise RuntimeError("telegram down")
        return SimpleNamespace(username=self.username)


@pytest.fixture
def bots(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "BOT_TOKEN", f"{PRIMARY_BOT_ID}:primary", raising=False)
    primary = FakeBot("letovpnbot")
    copycat = FakeBot("shukavpnb_bot")
    bot_registry.register_bot(PRIMARY_BOT_ID, Path("logo.png"), primary)
    bot_registry.register_bot(COPYCAT_BOT_ID, Path("logo.png"), copycat)
    yield SimpleNamespace(primary=primary, copycat=copycat)
    bot_registry.forget_bot(PRIMARY_BOT_ID)
    bot_registry.forget_bot(COPYCAT_BOT_ID)


@pytest.mark.anyio("asyncio")
async def test_return_url_points_to_invoice_bot(bots) -> None:
    assert await invoice_bot_return_url(COPYCAT_BOT_ID) == "https://t.me/shukavpnb_bot"


@pytest.mark.anyio("asyncio")
async def test_primary_and_unknown_bots_keep_configured_url(bots) -> None:
    assert await invoice_bot_return_url(PRIMARY_BOT_ID) is None
    assert await invoice_bot_return_url(None) is None
    assert await invoice_bot_return_url(3000) is None
    assert bots.primary.me_calls == 0


@pytest.mark.anyio("asyncio")
async def test_telegram_error_does_not_block_invoice(bots) -> None:
    bots.copycat.fail = True
    assert await invoice_bot_return_url(COPYCAT_BOT_ID) is None


class StubPlatega:
    is_configured = True

    def __init__(self) -> None:
        self.calls: list[Dict[str, Any]] = []

    async def create_payment_universal(self, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append(kwargs)
        return {"transactionId": "trx", "url": "https://platega/pay", "status": "PENDING"}


def _platega_service(monkeypatch: pytest.MonkeyPatch) -> tuple[PaymentService, StubPlatega, Dict[str, Any]]:
    stub = StubPlatega()
    service = PaymentService.__new__(PaymentService)  # type: ignore[call-arg]
    service.bot = None
    service.platega_service = stub
    captured: Dict[str, Any] = {}

    async def fake_create(*_: Any, **kwargs: Any) -> SimpleNamespace:
        captured.update(kwargs)
        return SimpleNamespace(id=1, created_at=datetime.utcnow())

    monkeypatch.setattr(payment_service_module, "create_platega_payment", fake_create, raising=False)
    monkeypatch.setattr(
        payment_service_module,
        "get_user_by_id",
        AsyncMock(return_value=SimpleNamespace(email=None, email_verified=False, username="u", telegram_id=1)),
    )
    monkeypatch.setattr(settings, "PLATEGA_MIN_AMOUNT_KOPEKS", 100, raising=False)
    monkeypatch.setattr(settings, "PLATEGA_MAX_AMOUNT_KOPEKS", 5_000_000, raising=False)
    monkeypatch.setattr(settings, "PLATEGA_RETURN_URL", "https://t.me/letovpnbot", raising=False)
    monkeypatch.setattr(settings, "PLATEGA_FAILED_URL", "https://t.me/letovpnbot", raising=False)
    return service, stub, captured


@pytest.mark.anyio("asyncio")
@pytest.mark.parametrize(
    ("bot_id", "expected"),
    [
        (COPYCAT_BOT_ID, "https://t.me/shukavpnb_bot"),
        (PRIMARY_BOT_ID, "https://t.me/letovpnbot"),
    ],
)
async def test_platega_invoice_returns_to_its_bot(bots, monkeypatch, bot_id, expected) -> None:
    service, stub, captured = _platega_service(monkeypatch)

    result = await service.create_platega_universal_payment(
        db=SimpleNamespace(),
        user_id=42,
        amount_kopeks=108_000,
        description="x",
        language="ru",
        metadata={"payment_router": {"bot_id": bot_id}},
    )

    assert result is not None
    assert stub.calls[0]["return_url"] == expected
    assert stub.calls[0]["failed_url"] == expected
    assert captured["return_url"] == expected
    assert captured["failed_url"] == expected


class StubWata:
    def __init__(self) -> None:
        self.calls: list[Dict[str, Any]] = []

    async def create_payment_link(self, **kwargs: Any) -> Dict[str, Any]:
        self.calls.append(kwargs)
        return {"id": "link", "url": "https://wata/pay"}


@pytest.mark.anyio("asyncio")
@pytest.mark.parametrize(
    ("bot_id", "expected"),
    [
        (COPYCAT_BOT_ID, "https://t.me/shukavpnb_bot"),
        # Основной бот: ссылки терминала из настроек (None — WataService подставит свои).
        (PRIMARY_BOT_ID, None),
    ],
)
async def test_wata_invoice_returns_to_its_bot(bots, monkeypatch, bot_id, expected) -> None:
    stub = StubWata()
    service = PaymentService.__new__(PaymentService)  # type: ignore[call-arg]
    service.bot = None
    service.wata_service = stub

    async def fake_create(**_: Any) -> SimpleNamespace:
        return SimpleNamespace(id=1, created_at=datetime.utcnow())

    async def no_snapshot(*_: Any) -> None:
        return None

    monkeypatch.setattr(payment_service_module, "create_wata_payment", fake_create, raising=False)
    monkeypatch.setattr(wata_mixin_module, "build_invoice_checkout_snapshot", no_snapshot)
    monkeypatch.setattr(settings, "WATA_MIN_AMOUNT_KOPEKS", 100, raising=False)
    monkeypatch.setattr(settings, "WATA_MAX_AMOUNT_KOPEKS", 5_000_000, raising=False)

    result = await service.create_wata_payment(
        db=SimpleNamespace(),
        user_id=42,
        amount_kopeks=29_000,
        description="x",
        metadata={"payment_router": {"bot_id": bot_id}},
    )

    assert result is not None
    assert stub.calls[0]["success_url"] == expected
    assert stub.calls[0]["fail_url"] == expected
