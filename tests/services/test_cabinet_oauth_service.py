from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app.database import universal_migration as migration
from app.services import cabinet_oauth_service as oauth


@pytest.mark.parametrize("provider", ["vk", "yandex"])
async def test_registration_survives_link_and_repeated_login(monkeypatch, provider):
    from app.database.crud import subscription

    engine = create_async_engine("sqlite+aiosqlite://")
    monkeypatch.setattr(migration, "engine", engine)
    user = SimpleNamespace(id=1, email="client@example.org", password_set_at=None)
    monkeypatch.setattr(oauth, "create_web_user", AsyncMock(return_value=user))
    monkeypatch.setattr(oauth, "get_user_by_id", AsyncMock(return_value=user))
    monkeypatch.setattr(oauth, "get_user_by_email", AsyncMock(return_value=user))
    monkeypatch.setattr(oauth, "hash_password", lambda _: "unused")
    monkeypatch.setattr(subscription, "create_trial_subscription", AsyncMock(return_value=None))
    try:
        assert await migration.create_user_oauth_identities_table()
        async with AsyncSession(engine, expire_on_commit=False) as db:
            first = oauth.OAuthProfile(provider, "123")
            other = "yandex" if provider == "vk" else "vk"
            second = oauth.OAuthProfile(other, "456", email=user.email, email_verified=True)
            assert await oauth.login_or_register(db, first) == (user, True)
            assert await oauth.login_or_register(db, second) == (user, False)
            assert await oauth.login_or_register(db, second) == (user, False)

            profile = await oauth.with_auth_flags(db, user, {})
            assert profile["registrationProvider"] == provider
            assert profile["linkedProviders"] == ["vk", "yandex"]
            assert profile["needsPassword"]
            assert (await oauth._get_identity(db, other, "456")).is_registration is False
    finally:
        await engine.dispose()


async def test_existing_oauth_table_and_legacy_profiles(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://")
    monkeypatch.setattr(migration, "engine", engine)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("""
                CREATE TABLE user_oauth_identities (
                    id INTEGER PRIMARY KEY, user_id INTEGER, provider TEXT, created_at DATETIME
                )
            """))
            await conn.execute(text("""
                INSERT INTO user_oauth_identities VALUES
                (1, 1, 'yandex', '2026-12-01 10:00:01'),
                (2, 1, 'vk', '2026-12-02 10:00:01')
            """))
        assert await migration.create_user_oauth_identities_table()
        assert await migration.create_user_oauth_identities_table()
        async with AsyncSession(engine) as db:
            user = SimpleNamespace(
                id=1, auth_source="web", first_name="Test", email=None,
                password_set_at=None, created_at=datetime(2026, 12, 1, 10),
            )
            assert await oauth._profile_providers(db, user) == (["vk", "yandex"], "yandex")
            user.auth_source = "app"
            assert await oauth._profile_providers(db, user) == (["vk", "yandex"], None)
            user.auth_source = "web"
            user.created_at -= timedelta(days=1)
            assert await oauth._profile_providers(db, user) == (["vk", "yandex"], None)
            user.id = 2
            assert await oauth._profile_providers(db, user) == ([], None)
    finally:
        await engine.dispose()
