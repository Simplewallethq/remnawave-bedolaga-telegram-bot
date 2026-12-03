"""Вход в кабинет через Яндекс ID, VK ID и MAX, резервный пароль и статус
подключения устройства (под префиксом /cabinet)."""

from __future__ import annotations

import hmac
import logging
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, BackgroundTasks, Depends, Header, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.models import User, UserStatus
from app.services import cabinet_oauth_service as oauth
from app.services import cabinet_password_service as passwords
from app.services.max_bot_service import safe_handle_update
from app.webapi.cabinet_dependencies import get_current_cabinet_user
from app.utils.signup_attribution import sanitize_signup_attribution
from app.webapi.dependencies import get_db_session
from app.webapi.routes.cabinet import _auth_response, _ensure_enabled

logger = logging.getLogger(__name__)

router = APIRouter()


class OAuthCallbackRequest(BaseModel):
    code: str = Field(..., min_length=1, max_length=2048)
    redirect_uri: str = Field(..., max_length=512)
    code_verifier: Optional[str] = Field(default=None, min_length=43, max_length=128)
    state: Optional[str] = Field(default=None, max_length=512)
    device_id: Optional[str] = Field(default=None, max_length=512, description="Только VK ID")
    ref: Optional[str] = Field(default=None, max_length=64, description="Реф-код (для новых)")
    attribution: Optional[Dict[str, Any]] = Field(default=None, description="Рекламные метки (для новых)")


@router.get("/auth/providers")
async def auth_providers() -> Dict[str, Any]:
    """Какие кнопки внешнего входа показать на сайте и открыт ли вход по паролю."""
    _ensure_enabled()
    return {
        "providers": oauth.public_providers(),
        "passwordLogin": bool(settings.CABINET_PASSWORD_LOGIN_ENABLED),
    }


@router.post("/auth/oauth/{provider}/callback")
async def oauth_callback(
    provider: str,
    payload: OAuthCallbackRequest,
    db: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """Код от провайдера → профиль → вход или регистрация → JWT кабинета."""
    _ensure_enabled()
    if provider not in oauth.REDIRECT_PROVIDERS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="provider_disabled")

    try:
        redirect_uri = oauth.ensure_redirect_uri(provider, payload.redirect_uri)
        profile = await oauth.fetch_profile(
            provider,
            code=payload.code,
            code_verifier=payload.code_verifier,
            device_id=payload.device_id,
            state=payload.state,
            redirect_uri=redirect_uri,
        )
        user, created = await oauth.login_or_register(
            db, profile, payload.ref, sanitize_signup_attribution(payload.attribution)
        )
    except oauth.OAuthError as error:
        level = logging.WARNING if error.upstream else logging.INFO
        logger.log(level, "OAuth %s: %s (%s)", provider, error.code, error)
        code = status.HTTP_502_BAD_GATEWAY if error.upstream else status.HTTP_400_BAD_REQUEST
        if error.code == "provider_disabled":
            code = status.HTTP_404_NOT_FOUND
        raise HTTPException(code, detail=error.code)

    if user.status == UserStatus.BLOCKED.value:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="User is blocked")
    if not created:
        await oauth.ensure_remnawave(db, user)

    response = await _auth_response(db, user)
    response["user"] = await oauth.with_auth_flags(db, user, response["user"])
    response["isNew"] = created
    return response


# ── Резервный пароль ──────────────────────────────────────────────────────

class SetPasswordRequest(BaseModel):
    password: str = Field(..., min_length=1, max_length=128)


@router.post("/auth/password")
async def set_password(
    payload: SetPasswordRequest,
    user: User = Depends(get_current_cabinet_user),
    db: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """Задать или сменить пароль для резервного входа «почта + пароль»."""
    try:
        await passwords.set_password(db, user, payload.password)
    except passwords.PasswordError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=error.code)
    return {"ok": True, "hasPassword": True}


# ── Реальное подключение устройства к VPN ─────────────────────────────────

# Кабинет опрашивает статус, пока человек настраивает приложение; в панель
# RemnaWave ходим не чаще раза в CONNECTION_CHECK_INTERVAL на пользователя.
CONNECTION_CHECK_INTERVAL = 10.0
_last_connection_check: Dict[int, float] = {}


@router.get("/connection-status")
async def connection_status(
    user: User = Depends(get_current_cabinet_user),
    db: AsyncSession = Depends(get_db_session),
) -> Dict[str, Any]:
    """Подключалось ли устройство к VPN: трафик или firstConnectedAt в RemnaWave.

    Сайт засчитывает по нему цель Метрики «connect» — именно подключение, а не
    копирование ключа или регистрацию.
    """
    if user.has_connected_to_vpn:
        return {"connected": True}

    subscription = getattr(user, "subscription", None)
    now = time.monotonic()
    last = _last_connection_check.get(user.id, 0.0)
    if subscription is None or not user.remnawave_uuid or now - last < CONNECTION_CHECK_INTERVAL:
        return {"connected": False}
    _last_connection_check[user.id] = now
    if len(_last_connection_check) > 10000:
        _last_connection_check.clear()

    from app.services.subscription_service import SubscriptionService

    service = SubscriptionService()
    if service.is_configured:
        # Та же синхронизация, что у бота: ставит has_connected_to_vpn и
        # начисляет бонус за первое подключение.
        await service.sync_subscription_usage(db, subscription)
        await db.refresh(user)
    return {"connected": bool(user.has_connected_to_vpn)}


@router.post("/auth/max/webhook", include_in_schema=False)
async def max_webhook(
    request: Request,
    background: BackgroundTasks,
    secret: Optional[str] = Header(default=None, alias="X-Max-Bot-Api-Secret"),
) -> Dict[str, Any]:
    """Апдейты бота MAX. Отвечаем сразу, обработку уводим в фон — иначе MAX
    повторит доставку, пока создаётся подписка и аккаунт в RemnaWave."""
    if not settings.is_max_auth_configured():
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Not found")

    expected = settings.MAX_WEBHOOK_SECRET.strip()
    if expected and not hmac.compare_digest(secret or "", expected):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Forbidden")

    try:
        update = await request.json()
    except Exception:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Invalid JSON")
    if isinstance(update, dict):
        background.add_task(safe_handle_update, update)
    return {"ok": True}
