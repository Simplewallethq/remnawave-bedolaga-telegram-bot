"""POST /api/users/{id}/erase и /api/devices/{id}/remove, отзыв сессий кабинета, telegram_linked."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

import app.services.remnawave_service as remnawave_service_module
import app.webapi.dependencies as dependencies
import app.webapi.routes.app_users as app_users
import app.webapi.routes.auth_otp as auth_otp
import app.webapi.routes.cabinet as cabinet
import app.webapi.routes.devices as devices
import app.webapi.routes.users as admin_users
from app.config import settings
from app.database.crud.device_link import create_device_link
from app.database.crud.trial_usage_hash import is_device_trial_used
from app.database.crud.user import create_web_user
from app.database.models import (
    Base,
    DeviceBindingCode,
    DeviceLink,
    Subscription,
    Transaction,
    TrialUsageHash,
    User,
    UserStatus,
)
from app.webapi.schemas.auth_otp import AppOtpVerifyRequest
from app.webapi.schemas.users import UserUpdateRequest
from app.services.cabinet_auth_service import cabinet_auth_service
from app.webapi.cabinet_dependencies import get_current_cabinet_user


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


@pytest.fixture
def db_stub():
    return SimpleNamespace(get=AsyncMock(return_value=None), rollback=AsyncMock())


@pytest.fixture
def client(db_stub):
    app = FastAPI()
    app.include_router(app_users.router, prefix="/api/users")

    async def _session():
        yield db_stub

    app.dependency_overrides[dependencies.get_db_session] = _session
    return TestClient(app), app


def _with_valid_key(app):
    app.dependency_overrides[dependencies.require_api_token] = lambda: SimpleNamespace(id=1)


# ---------------------------------------------------------------- 4.1 маршрут


def test_erase_without_api_key_is_rejected(client, monkeypatch):
    http, _ = client
    erase = AsyncMock()
    monkeypatch.setattr(app_users, "erase_user", erase)

    assert http.post("/api/users/1/erase").status_code == 401
    erase.assert_not_awaited()


def test_erase_with_invalid_api_key_is_rejected(client, monkeypatch):
    http, _ = client
    erase = AsyncMock()
    monkeypatch.setattr(app_users, "erase_user", erase)
    monkeypatch.setattr(dependencies.web_api_token_service, "authenticate", AsyncMock(return_value=None))

    assert http.post("/api/users/1/erase", headers={"X-API-Key": "wrong"}).status_code == 401
    erase.assert_not_awaited()


def test_erase_contract(client, monkeypatch):
    http, app = client
    _with_valid_key(app)

    monkeypatch.setattr(app_users, "erase_user", AsyncMock(return_value=True))
    response = http.post("/api/users/1/erase")
    assert (response.status_code, response.json()) == (200, {"status": "erased"})

    monkeypatch.setattr(app_users, "erase_user", AsyncMock(return_value=False))
    response = http.post("/api/users/1/erase")
    assert (response.status_code, response.json()) == (404, {"detail": "user not found"})

    monkeypatch.setattr(
        app_users, "erase_user", AsyncMock(side_effect=app_users.AccountEraseError("remnawave error"))
    )
    assert http.post("/api/users/1/erase").status_code == 503


@pytest.mark.parametrize("secret", ["", "too-short"])
def test_erase_without_secret_returns_503(client, db_stub, monkeypatch, secret):
    http, app = client
    _with_valid_key(app)
    monkeypatch.setattr(settings, "TRIAL_HASH_SECRET", secret)
    db_stub.get.return_value = SimpleNamespace(status=UserStatus.ACTIVE.value)

    response = http.post("/api/users/1/erase")

    assert response.status_code == 503
    assert "TRIAL_HASH_SECRET" in response.json()["detail"]


# ---------------------------------------------------------------- 4.2 сессии кабинета


async def test_cabinet_jwt_of_erased_user_is_rejected():
    async with _db() as db:
        user = await create_web_user(db, email="a@example.com", password_hash="x")
        token = cabinet_auth_service.issue_token(user)
        request = Request({"type": "http", "headers": [(b"authorization", f"Bearer {token}".encode())]})
        assert (await get_current_cabinet_user(request, db)).id == user.id

        user.status = UserStatus.ERASED.value
        await db.commit()

        with pytest.raises(HTTPException) as exc_info:
            await get_current_cabinet_user(request, db)
        assert exc_info.value.status_code == 401


# ---------------------------------------------------------------- 4.3 telegram_linked


@pytest.mark.parametrize("telegram_id, linked", [(777, True), (None, False)])
async def test_telegram_linked_in_subscription_responses(telegram_id, linked):
    async with _db() as db:
        user = await create_web_user(db, email="a@example.com", password_hash="x")
        user.telegram_id = telegram_id
        subscription = Subscription(user_id=user.id, end_date=datetime.utcnow() + timedelta(days=3))
        db.add(subscription)
        await db.commit()
        await create_device_link(db, subscription.id, "dev-1")

        by_user = await app_users.get_user_subscription(user.id, None, db)
        by_device = await devices.get_device_subscription("dev-1", None, db)

        assert by_user.telegram_linked is linked
        assert by_device.telegram_linked is linked


async def test_subscription_of_erased_user_is_not_found():
    async with _db() as db:
        user = await create_web_user(db, email="a@example.com", password_hash="x")
        user.status = UserStatus.ERASED.value
        db.add(Subscription(user_id=user.id, end_date=datetime.utcnow() + timedelta(days=3)))
        await db.commit()

        with pytest.raises(HTTPException) as exc_info:
            await app_users.get_user_subscription(user.id, None, db)

        assert exc_info.value.status_code == 404
        assert exc_info.value.detail == "user not found"


# ---------------------------------------------------------------- 5.5 admin PATCH и SSE


@pytest.mark.parametrize("current, requested", [(UserStatus.ACTIVE, "erased"), (UserStatus.ERASED, "active")])
async def test_admin_patch_cannot_set_or_clear_erased(current, requested):
    async with _db() as db:
        user = await create_web_user(db, email="a@example.com", password_hash="x")
        user.status = current.value
        user_id = user.id
        await db.commit()

        with pytest.raises(HTTPException) as exc_info:
            await admin_users.update_user_endpoint(user_id, UserUpdateRequest(status=requested), None, db)

        assert exc_info.value.status_code == 400
        db.expire_all()
        assert (await db.get(User, user_id)).status == current.value


async def test_admin_patch_rejects_any_change_to_erased_user():
    async with _db() as db:
        user = await create_web_user(db, email="a@example.com", password_hash="x")
        user.status = UserStatus.ERASED.value
        user_id = user.id
        await db.commit()

        with pytest.raises(HTTPException) as exc_info:
            await admin_users.update_user_endpoint(user_id, UserUpdateRequest(first_name="Bob"), None, db)

        assert exc_info.value.status_code == 400
        db.expire_all()
        assert (await db.get(User, user_id)).first_name is None


async def test_sse_ticket_issued_before_erase_is_rejected(monkeypatch):
    monkeypatch.setattr(settings, "CABINET_ENABLED", True)
    monkeypatch.setattr(settings, "CABINET_NOTIFICATIONS_ENABLED", True)
    async with _db() as db:

        async def _get_db():
            yield db

        monkeypatch.setattr(cabinet, "get_db", _get_db)
        user = await create_web_user(db, email="a@example.com", password_hash="x")
        ticket = cabinet_auth_service.issue_sse_ticket(user)
        request = Request({"type": "http", "headers": []})
        await cabinet.stream_notifications(request, ticket, None)  # до стирания тикет годен

        user.status = UserStatus.ERASED.value
        await db.commit()

        with pytest.raises(HTTPException) as exc_info:
            await cabinet.stream_notifications(request, ticket, None)
        assert exc_info.value.status_code == 401


# ---------------------------------------------------------------- 5.6 удаление устройства гостя

OWNER_UUID = "rw-owner"


@pytest.fixture
def remnawave_devices(monkeypatch):
    api = SimpleNamespace(remove_device=AsyncMock(return_value=True))

    class _FakeRemnaWaveService:
        @asynccontextmanager
        async def get_api_client(self):
            yield api

    monkeypatch.setattr(remnawave_service_module, "RemnaWaveService", _FakeRemnaWaveService)
    monkeypatch.setattr(settings, "TRIAL_HASH_SECRET", "s" * 32)
    return api


async def _owner_with_guest(db):
    owner = await create_web_user(db, email="owner@example.com", password_hash="x")
    owner.remnawave_uuid = OWNER_UUID
    end_date = datetime.utcnow() + timedelta(days=30)
    subscription = Subscription(user_id=owner.id, end_date=end_date, subscription_url="https://sub/owner")
    db.add(subscription)
    await db.flush()
    db.add_all(
        [
            DeviceLink(subscription_id=subscription.id, device_id="owner-phone"),
            DeviceLink(subscription_id=subscription.id, device_id="guest-phone"),
            DeviceBindingCode(
                subscription_id=subscription.id, code="ABC123", expires_at=end_date, used_device_id="guest-phone"
            ),
            Transaction(user_id=owner.id, type="subscription_payment", amount_kopeks=100),
        ]
    )
    await db.commit()
    return owner.id, subscription.id, end_date


async def _count(db, model, *where):
    return (await db.execute(select(func.count()).select_from(model).where(*where))).scalar_one()


async def test_remove_guest_device_keeps_owner_untouched(remnawave_devices, monkeypatch):
    async with _db() as db:
        owner_id, subscription_id, end_date = await _owner_with_guest(db)

        assert await devices.remove_device_endpoint("guest-phone", None, db) == {"status": "removed"}

        remnawave_devices.remove_device.assert_awaited_once_with(OWNER_UUID, "guest-phone")
        db.expire_all()
        assert [link.device_id for link in (await db.execute(select(DeviceLink))).scalars()] == ["owner-phone"]
        assert (await db.execute(select(DeviceBindingCode.used_device_id))).scalar_one() is None
        assert await _count(db, TrialUsageHash, TrialUsageHash.kind == TrialUsageHash.KIND_DEVICE) == 1
        owner = await db.get(User, owner_id)
        assert owner.status == UserStatus.ACTIVE.value and owner.email == "owner@example.com"
        assert owner.remnawave_uuid == OWNER_UUID
        subscription = await db.get(Subscription, subscription_id)
        assert subscription.subscription_url == "https://sub/owner" and subscription.end_date == end_date
        assert await _count(db, Transaction) == 1

        # Новый email-аккаунт на этом устройстве триал не получает.
        assert await is_device_trial_used(db, "guest-phone")
        for name in ("_verify_registration_code", "_provision_remnawave", "ensure_remnawave_account"):
            monkeypatch.setattr(auth_otp, name, AsyncMock())
        response = await auth_otp.verify_otp(
            AppOtpVerifyRequest(email="guest@example.com", code="123456", device_id="guest-phone"), None, db
        )
        new_subscription = (
            await db.execute(select(Subscription).where(Subscription.user_id == response.user_id))
        ).scalar_one()
        assert new_subscription.used_trial_failed is True


async def test_remove_unlinked_device_is_a_noop(remnawave_devices):
    async with _db() as db:
        await _owner_with_guest(db)

        assert await devices.remove_device_endpoint("unknown", None, db) == {"status": "removed"}

        remnawave_devices.remove_device.assert_not_awaited()
        assert await _count(db, DeviceLink) == 2
        assert await _count(db, TrialUsageHash) == 0


@pytest.mark.parametrize(
    "breakage",
    [
        lambda api: setattr(api.remove_device, "return_value", False),
        lambda api: setattr(api.remove_device, "side_effect", RuntimeError("down")),
    ],
)
async def test_remove_device_remnawave_failure_returns_503_and_db_unchanged(remnawave_devices, breakage):
    breakage(remnawave_devices)
    async with _db() as db:
        await _owner_with_guest(db)

        with pytest.raises(HTTPException) as exc_info:
            await devices.remove_device_endpoint("guest-phone", None, db)

        assert exc_info.value.status_code == 503
        assert await _count(db, DeviceLink) == 2
        assert await _count(db, TrialUsageHash) == 0
        assert (await db.execute(select(DeviceBindingCode.used_device_id))).scalar_one() == "guest-phone"


def test_remove_device_requires_api_key(monkeypatch):
    app = FastAPI()
    app.include_router(devices.router, prefix="/api/devices")
    remove = AsyncMock()
    monkeypatch.setattr(devices, "remove_device", remove)

    assert TestClient(app).post("/api/devices/dev-1/remove").status_code == 401
    remove.assert_not_awaited()


@pytest.mark.parametrize("status_code, removed", [(404, True), (500, False)])
async def test_remnawave_remove_device_treats_404_as_removed(status_code, removed):
    from app.external.remnawave_api import RemnaWaveAPI, RemnaWaveAPIError

    api = RemnaWaveAPI("https://panel.invalid", "key")
    api._make_request = AsyncMock(side_effect=RemnaWaveAPIError("x", status_code=status_code))

    assert await api.remove_device("uuid", "hwid") is removed
