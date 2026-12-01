"""Письмо с кодом входа уходит и тем, кто отписался от рассылок."""

from __future__ import annotations

import pytest

from app.config import settings
from app.services import email_service


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class _Resp:
    status = 202

    async def text(self) -> str:
        return ""

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


class _Session:
    sent: list = []

    def __init__(self, *args, **kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def post(self, url, json=None, headers=None):
        _Session.sent.append(json)
        return _Resp()


@pytest.mark.anyio
async def test_otp_bypasses_global_unsubscribes(monkeypatch):
    monkeypatch.setattr(settings, "SENDGRID_MOCK", False)
    monkeypatch.setattr(settings, "SENDGRID_API_KEY", "key")
    monkeypatch.setattr(settings, "SENDGRID_FROM_EMAIL", "no-reply@example.com")
    monkeypatch.setattr(email_service.aiohttp, "ClientSession", _Session)
    _Session.sent.clear()

    await email_service.send_otp_email("user@example.com", "123456")

    payload = _Session.sent[0]
    assert payload["mail_settings"] == {"bypass_unsubscribe_management": {"enable": True}}
    assert payload["personalizations"][0]["to"] == [{"email": "user@example.com"}]
