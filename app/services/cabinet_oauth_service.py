"""Вход в личный кабинет через внешние аккаунты: Яндекс ID, VK ID, MAX.

Яндекс и VK — OAuth 2.0 authorization code + PKCE. Редирект к провайдеру и
приём кода делает сайт (state и code_verifier живут в sessionStorage браузера),
бэкенд меняет код на токен своим секретом, читает профиль и логинит-или-
регистрирует пользователя. MAX OAuth не даёт: профиль приходит из апдейта бота
(см. max_bot_service), дальше тот же login_or_register.

Регистрация повторяет вход по почте: веб-пользователь (auth_source="web"),
реферер из ref, триальная подписка, аккаунт в RemnaWave.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

import aiohttp
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.crud.user import (
    create_web_user,
    get_user_by_email,
    get_user_by_id,
    get_user_by_referral_code,
)
from app.database.models import User, UserOAuthIdentity
from app.utils.passwords import hash_password
from app.utils.validators import validate_email

logger = logging.getLogger(__name__)

PROVIDER_YANDEX = "yandex"
PROVIDER_VK = "vk"
PROVIDER_MAX = "max"
REDIRECT_PROVIDERS = (PROVIDER_YANDEX, PROVIDER_VK)


class OAuthError(Exception):
    """Ошибка входа; code уходит фронту в detail."""

    def __init__(self, code: str, message: str = "", *, upstream: bool = False):
        super().__init__(message or code)
        self.code = code
        self.upstream = upstream  # True — сбой на стороне провайдера (502)


@dataclass
class OAuthProfile:
    provider: str
    provider_user_id: str
    email: Optional[str] = None
    # Почту провайдер подтвердил — по ней можно привязать существующий аккаунт.
    email_verified: bool = False
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    username: Optional[str] = None

    @property
    def display_name(self) -> Optional[str]:
        full = " ".join(p for p in (self.first_name, self.last_name) if p).strip()
        return full or self.username or None


# ── Конфиг для фронта ─────────────────────────────────────────────────────

def public_providers() -> List[Dict[str, Any]]:
    """Включённые способы входа и всё, что нужно сайту для редиректа."""
    providers: List[Dict[str, Any]] = []
    if settings.is_vk_id_configured():
        providers.append({
            "id": PROVIDER_VK,
            "type": "oauth",
            "authorizeUrl": settings.VK_ID_AUTHORIZE_URL,
            "clientId": settings.VK_ID_CLIENT_ID.strip(),
            "scope": settings.VK_ID_SCOPE.strip(),
        })
    if settings.is_yandex_oauth_configured():
        providers.append({
            "id": PROVIDER_YANDEX,
            "type": "oauth",
            "authorizeUrl": settings.YANDEX_OAUTH_AUTHORIZE_URL,
            "clientId": settings.YANDEX_OAUTH_CLIENT_ID.strip(),
            "scope": "",
        })
    if settings.is_max_auth_configured():
        providers.append({
            "id": PROVIDER_MAX,
            "type": "bot",
            "botUrl": f"https://max.ru/{settings.MAX_BOT_USERNAME.strip().lstrip('@')}",
        })
    return providers


def ensure_redirect_uri(provider: str, redirect_uri: str) -> str:
    """redirect_uri должен вести на нашу страницу приёма кода этого провайдера."""
    for base in settings.get_cabinet_oauth_redirect_bases():
        if redirect_uri == f"{base}/app/auth/oauth/{provider}":
            return redirect_uri
    raise OAuthError("invalid_redirect_uri")


# ── HTTP к провайдерам ────────────────────────────────────────────────────

def _timeout() -> aiohttp.ClientTimeout:
    return aiohttp.ClientTimeout(total=max(3, settings.CABINET_OAUTH_HTTP_TIMEOUT_SECONDS))


async def _read_json(response: aiohttp.ClientResponse) -> Dict[str, Any]:
    try:
        data = await response.json(content_type=None)
    except Exception:
        text = (await response.text())[:300]
        raise OAuthError("provider_error", f"HTTP {response.status}: {text}", upstream=True)
    if not isinstance(data, dict):
        raise OAuthError("provider_error", f"HTTP {response.status}: не объект", upstream=True)
    return data


def _provider_rejected(data: Dict[str, Any], status: int) -> OAuthError:
    error = str(data.get("error") or "")
    description = str(data.get("error_description") or "")
    # invalid_grant/invalid_request — код протух, уже использован или подделан.
    if status < 500 and error:
        return OAuthError("invalid_code", f"{error}: {description}")
    return OAuthError("provider_error", f"HTTP {status} {error}: {description}", upstream=True)


async def fetch_yandex_profile(code: str, code_verifier: Optional[str]) -> OAuthProfile:
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "client_id": settings.YANDEX_OAUTH_CLIENT_ID.strip(),
        "client_secret": settings.YANDEX_OAUTH_CLIENT_SECRET.strip(),
    }
    if code_verifier:
        form["code_verifier"] = code_verifier

    try:
        async with aiohttp.ClientSession(timeout=_timeout()) as session:
            async with session.post(settings.YANDEX_OAUTH_TOKEN_URL, data=form) as resp:
                token_data = await _read_json(resp)
                if resp.status != 200 or not token_data.get("access_token"):
                    raise _provider_rejected(token_data, resp.status)

            headers = {"Authorization": f"OAuth {token_data['access_token']}"}
            async with session.get(
                settings.YANDEX_OAUTH_USERINFO_URL, params={"format": "json"}, headers=headers
            ) as resp:
                info = await _read_json(resp)
                if resp.status != 200:
                    raise OAuthError("provider_error", f"info HTTP {resp.status}", upstream=True)
    except (aiohttp.ClientError, asyncio.TimeoutError) as error:
        raise OAuthError("provider_unavailable", str(error), upstream=True)

    uid = str(info.get("id") or "").strip()
    if not uid:
        raise OAuthError("provider_error", "Яндекс не вернул id", upstream=True)

    # default_email — почта Яндекс-аккаунта, Яндекс её подтверждает.
    email = (info.get("default_email") or "").strip().lower() or None
    return OAuthProfile(
        provider=PROVIDER_YANDEX,
        provider_user_id=uid,
        email=email,
        email_verified=bool(email),
        first_name=info.get("first_name") or None,
        last_name=info.get("last_name") or None,
        username=info.get("login") or info.get("display_name") or None,
    )


async def fetch_vk_profile(
    code: str,
    code_verifier: str,
    device_id: str,
    state: str,
    redirect_uri: str,
) -> OAuthProfile:
    client_id = settings.VK_ID_CLIENT_ID.strip()
    form = {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": code_verifier,
        "client_id": client_id,
        "device_id": device_id,
        "redirect_uri": redirect_uri,
        "state": state,
    }

    try:
        async with aiohttp.ClientSession(timeout=_timeout()) as session:
            async with session.post(settings.VK_ID_TOKEN_URL, data=form) as resp:
                token_data = await _read_json(resp)
                if resp.status != 200 or token_data.get("error") or not token_data.get("access_token"):
                    raise _provider_rejected(token_data, resp.status)
            # VK возвращает state эхом — дополнительная сверка.
            if token_data.get("state") and token_data["state"] != state:
                raise OAuthError("invalid_state", "VK вернул другой state")

            async with session.post(
                settings.VK_ID_USERINFO_URL,
                data={"client_id": client_id, "access_token": token_data["access_token"]},
            ) as resp:
                info = await _read_json(resp)
                if resp.status != 200 or info.get("error"):
                    raise OAuthError("provider_error", f"user_info HTTP {resp.status}", upstream=True)
    except (aiohttp.ClientError, asyncio.TimeoutError) as error:
        raise OAuthError("provider_unavailable", str(error), upstream=True)

    vk_user = info.get("user") or {}
    uid = str(vk_user.get("user_id") or token_data.get("user_id") or "").strip()
    if not uid:
        raise OAuthError("provider_error", "VK ID не вернул user_id", upstream=True)

    # VK ID отдаёт email только подтверждённый и только при выданном доступе email.
    email = (vk_user.get("email") or "").strip().lower() or None
    return OAuthProfile(
        provider=PROVIDER_VK,
        provider_user_id=uid,
        email=email,
        email_verified=bool(email),
        first_name=vk_user.get("first_name") or None,
        last_name=vk_user.get("last_name") or None,
    )


async def fetch_profile(
    provider: str,
    *,
    code: str,
    code_verifier: Optional[str],
    device_id: Optional[str],
    state: Optional[str],
    redirect_uri: str,
) -> OAuthProfile:
    if provider == PROVIDER_YANDEX:
        if not settings.is_yandex_oauth_configured():
            raise OAuthError("provider_disabled")
        return await fetch_yandex_profile(code, code_verifier)
    if provider == PROVIDER_VK:
        if not settings.is_vk_id_configured():
            raise OAuthError("provider_disabled")
        if not code_verifier or not device_id or not state:
            raise OAuthError("invalid_request", "VK ID: нужны code_verifier, device_id и state")
        return await fetch_vk_profile(code, code_verifier, device_id, state, redirect_uri)
    raise OAuthError("provider_disabled")


# ── Вход или регистрация ──────────────────────────────────────────────────

async def _get_identity(db: AsyncSession, provider: str, uid: str) -> Optional[UserOAuthIdentity]:
    result = await db.execute(
        select(UserOAuthIdentity).where(
            UserOAuthIdentity.provider == provider,
            UserOAuthIdentity.provider_user_id == uid,
        )
    )
    return result.scalar_one_or_none()


def _new_identity(user_id: int, profile: OAuthProfile, *, is_registration: bool) -> UserOAuthIdentity:
    now = datetime.utcnow()
    return UserOAuthIdentity(
        user_id=user_id,
        provider=profile.provider,
        provider_user_id=profile.provider_user_id,
        is_registration=is_registration,
        email=profile.email,
        display_name=(profile.display_name or "")[:255] or None,
        created_at=now,
        last_login_at=now,
    )


async def _register_user(
    db: AsyncSession,
    profile: OAuthProfile,
    ref: Optional[str],
    attribution: Optional[Dict[str, str]] = None,
) -> User:
    from app.database.crud.subscription import create_trial_subscription
    from app.webapi.routes.cabinet import _provision_remnawave

    referred_by_id = None
    if ref:
        referrer = await get_user_by_referral_code(db, ref.strip())
        if referrer:
            referred_by_id = referrer.id

    # Почту берём, только если она подтверждена и ещё ни за кем не числится.
    email = profile.email if profile.email_verified and profile.email else None
    if email and (not validate_email(email) or await get_user_by_email(db, email)):
        email = None

    user = await create_web_user(
        db,
        email=email,
        # Вход без пароля: хэш заведомо непригодный, как у passwordless-почты.
        password_hash=hash_password(secrets.token_urlsafe(32)),
        referred_by_id=referred_by_id,
        first_name=profile.first_name or profile.username,
        signup_attribution=attribution,
    )
    if email:
        user.email_verified = True
    if profile.last_name:
        user.last_name = profile.last_name[:255]
    db.add(_new_identity(user.id, profile, is_registration=True))
    await db.commit()

    try:
        subscription = await create_trial_subscription(db, user.id)
    except Exception:
        logger.exception("Не удалось создать триальную подписку для %s:%s",
                         profile.provider, profile.provider_user_id)
        subscription = None
    if subscription is not None:
        await _provision_remnawave(db, subscription)

    logger.info("Регистрация через %s: user %s", profile.provider, user.id)
    return user


async def login_or_register(
    db: AsyncSession,
    profile: OAuthProfile,
    ref: Optional[str] = None,
    attribution: Optional[Dict[str, str]] = None,
) -> Tuple[User, bool]:
    """Возвращает (пользователь, создан_ли_сейчас)."""
    identity = await _get_identity(db, profile.provider, profile.provider_user_id)
    if identity is not None:
        identity.last_login_at = datetime.utcnow()
        if profile.email and not identity.email:
            identity.email = profile.email
        await db.commit()
        user = await get_user_by_id(db, identity.user_id)
        if user is None:
            raise OAuthError("user_not_found")
        return user, False

    # Подтверждённая почта уже есть в кабинете — привязываем к тому аккаунту,
    # чтобы человек, входивший по почте, не получил второй пустой аккаунт.
    if profile.email and profile.email_verified:
        existing = await get_user_by_email(db, profile.email)
        if existing is not None:
            db.add(_new_identity(existing.id, profile, is_registration=False))
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                return await login_or_register(db, profile, ref, attribution)
            logger.info("Привязан %s к существующему user %s по почте", profile.provider, existing.id)
            return existing, False

    try:
        user = await _register_user(db, profile, ref, attribution)
    except IntegrityError:
        # Параллельный вход тем же аккаунтом успел создать привязку.
        await db.rollback()
        identity = await _get_identity(db, profile.provider, profile.provider_user_id)
        if identity is None:
            raise
        user = await get_user_by_id(db, identity.user_id)
        if user is None:
            raise OAuthError("user_not_found")
        return user, False

    return user, True


async def ensure_remnawave(db: AsyncSession, user: User) -> None:
    from app.webapi.routes.cabinet import ensure_remnawave_account

    await ensure_remnawave_account(db, user)


async def _profile_providers(db: AsyncSession, user: User) -> Tuple[List[str], Optional[str]]:
    identity = UserOAuthIdentity
    result = await db.execute(
        select(identity.provider, identity.is_registration, identity.created_at)
        .where(identity.user_id == user.id)
        .order_by(identity.created_at, identity.id)
    )
    rows = result.all()
    providers = sorted({row.provider for row in rows})
    registration = next((row.provider for row in rows if row.is_registration), None)

    # До появления флага только внешняя регистрация в кабинете заполняла имя.
    # Учитываем первую привязку сразу после создания пользователя (два коммита).
    if (
        not registration and rows and rows[0].is_registration is None
        and user.auth_source == "web" and user.first_name and user.created_at
        and timedelta(0) <= rows[0].created_at - user.created_at <= timedelta(seconds=5)
    ):
        registration = rows[0].provider
    return providers, registration


async def with_auth_flags(db: AsyncSession, user: User, profile: Dict[str, Any]) -> Dict[str, Any]:
    """Дополняет профиль: чем входил и нужно ли попросить резервный пароль.

    Просим всех, кто входит через внешний аккаунт. Логин резервного входа —
    почта, а у кого её нет (Яндекс-аккаунт по телефону) — leto<номер аккаунта>.
    """
    from app.services.cabinet_password_service import login_for

    providers, registration = await _profile_providers(db, user)
    has_password = bool(user.password_set_at)
    return {
        **profile,
        "login": login_for(user),
        "linkedProviders": providers,
        "registrationProvider": registration,
        "needsPassword": bool(providers) and not has_password,
    }
