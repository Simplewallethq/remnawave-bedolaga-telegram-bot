from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Security, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database.crud.device_binding_code import (
    CONSUME_EXPIRED,
    CONSUME_NOT_FOUND,
    CONSUME_OK,
    CONSUME_USED,
    consume_binding_code,
)
from app.database.crud.device_link import (
    count_device_links,
    create_device_link,
    get_device_link,
    get_subscription_by_device_id,
    reactivate_device_link,
    rebind_device_link,
)
from app.database.crud.share_token import (
    ACTIVATE_DEAD,
    ACTIVATE_LIMIT,
    ACTIVATE_NOT_FOUND,
    ACTIVATE_OK,
    ACTIVATE_SUB_INACTIVE,
    activate_share_code,
)

from app.database.crud.subscription import get_subscription_by_short_uuid

from app.database.models import Subscription
from app.services.account_erase_service import AccountEraseError, remove_device
from app.utils.install_referrer import apply_app_name, apply_install_referrer
from app.utils.subscription_code import extract_subscription_code

from ..dependencies import get_db_session, require_api_token
from ..schemas.devices import BindByCodeRequest, DeviceLinkRequest, DeviceLinkResponse
from ..schemas.subscriptions import SubscriptionResponse
from .subscriptions import _serialize_subscription

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get(
    "/{device_id}/subscription",
    response_model=SubscriptionResponse,
    summary="Get subscription by device_id",
    responses={404: {"description": "Device not found"}},
)
async def get_device_subscription(
    device_id: str,
    _=Security(require_api_token),
    db: AsyncSession = Depends(get_db_session),
) -> SubscriptionResponse:
    """BOT-05: Lookup subscription by device_id. Returns 404 if device not found."""
    subscription = await get_subscription_by_device_id(db, device_id)
    if not subscription:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Device not found",
        )
    # Этот эндпоинт вызывает только teleVpn при поллинге статуса устройства,
    # поэтому успешный ответ означает вход в приложение через Telegram
    # (deep-link или код привязки). Email-логин ставит флаг в auth_otp.py.
    user = subscription.user
    if user is not None and not user.has_used_mobile_app:
        user.has_used_mobile_app = True
        await db.commit()
    response = _serialize_subscription(subscription)
    response.connected_devices = await count_device_links(db, subscription.id)
    response.telegram_linked = user is not None and user.telegram_id is not None
    return response


@router.get(
    "/{device_id}/revoked",
    summary="Was this device removed from the cabinet or the bot?",
)
async def is_device_revoked(
    device_id: str,
    _=Security(require_api_token),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    """Неизвестное устройство не считается отозванным: оно просто ещё не привязано."""
    link = await get_device_link(db, device_id)
    return {"revoked": bool(link is not None and link.revoked_at is not None)}


@router.post(
    "/{device_id}/remove",
    summary="Remove this device from its subscription (account deletion of a guest device)",
    responses={503: {"description": "Remnawave failed; nothing changed, safe to retry"}},
)
async def remove_device_endpoint(
    device_id: str,
    _=Security(require_api_token),
    db: AsyncSession = Depends(get_db_session),
) -> dict:
    """Идемпотентно: непривязанное устройство → 200. Аккаунт владельца подписки не меняется."""
    try:
        await remove_device(db, device_id)
    except AccountEraseError as error:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(error))
    return {"status": "removed"}


@router.post(
    "/{device_id}/link",
    response_model=DeviceLinkResponse,
    status_code=status.HTTP_200_OK,
    summary="Link device to subscription",
    responses={
        404: {"description": "Subscription not found"},
        422: {"description": "Device limit exceeded on the target subscription"},
    },
)
async def link_device(
    device_id: str,
    payload: DeviceLinkRequest,
    _=Security(require_api_token),
    db: AsyncSession = Depends(get_db_session),
) -> DeviceLinkResponse:
    """BOT-06: Bind device_id to a subscription. Enforces device limit per D-03.

    If the device is already linked to a different subscription it is moved
    (re-bound) to the new one — there is no 409. The target subscription's
    device_limit is still enforced against the link count *excluding* the
    incoming device (since the link is moved in place, not duplicated).
    """
    # Fetch subscription
    result = await db.execute(
        select(Subscription).where(Subscription.id == payload.subscription_id)
    )
    subscription = result.scalar_one_or_none()
    if not subscription:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found",
        )

    existing = await get_device_link(db, device_id)
    if existing and existing.subscription_id == subscription.id:
        # Idempotent: already linked to the same subscription.
        await reactivate_device_link(db, existing)
        return DeviceLinkResponse(
            device_id=device_id,
            subscription_id=subscription.id,
            linked_at=existing.linked_at,
        )

    # Enforce device limit on the TARGET subscription. The incoming device is
    # never on the target yet (otherwise we'd have returned above), so the raw
    # count is the right comparison even for rebinds.
    #
    # Skipped when the caller has already identified the owner in Telegram —
    # the same position /start d_<device_id> is in, and that path deliberately
    # does not enforce it either.
    if payload.enforce_device_limit:
        count = await count_device_links(db, subscription.id)
        limit = subscription.device_limit or 1
        if count >= limit:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail=f"Device limit exceeded ({count}/{limit})",
            )

    if existing is not None:
        logger.info(
            "Rebinding device %s from subscription %s to %s",
            device_id, existing.subscription_id, subscription.id,
        )
        link = await rebind_device_link(db, existing, subscription.id)
    else:
        link = await create_device_link(db, subscription.id, device_id)

    return DeviceLinkResponse(
        device_id=device_id,
        subscription_id=subscription.id,
        linked_at=link.linked_at,
    )


@router.post(
    "/bind-by-code",
    response_model=SubscriptionResponse,
    status_code=status.HTTP_200_OK,
    summary="Bind device to a subscription using a binding code or subscription link",
    responses={
        404: {"description": "Code not found, expired, or already used"},
        422: {"description": "Device limit exceeded on the target subscription"},
    },
)
async def bind_device_by_code(
    payload: BindByCodeRequest,
    _=Security(require_api_token),
    db: AsyncSession = Depends(get_db_session),
) -> SubscriptionResponse:
    """Validate a code and bind the supplied device_id to its subscription.

    `code` accepts three things:
    1. личный одноразовый код привязки (`device_binding_codes`);
    2. многоразовый share-код страницы «Поделиться доступом» (`share_tokens`);
    3. код подписки — `subscriptions.remnawave_short_uuid`, он же хвост ссылки
       вида `https://letovpn.com/sub/-BgpfZQ062Td9Fpk`; ссылку можно прислать
       целиком, она нормализуется до кода.

    Flow:
    1. Atomically consume the code (404 if missing/expired/used).
    2. If the device is already linked to the SAME subscription — idempotent success.
    3. If the device is linked to a DIFFERENT subscription — move it (rebind).
    4. If the target subscription is at its device_limit — 422.
    5. Otherwise create the DeviceLink and return the subscription payload.

    A valid binding code is treated as the user's explicit consent to attach
    this device to the code's subscription, so a pre-existing link to another
    subscription is silently replaced rather than rejected with 409.
    """
    code, is_link = extract_subscription_code(payload.code)
    if not code:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Code not found")

    if is_link:
        # Ссылка не может быть кодом привязки или share-кодом — сразу к подписке.
        return await _bind_via_subscription_code(db, payload, code)

    existing_link = await get_device_link(db, payload.device_id)

    subscription, consume_status = await consume_binding_code(
        db, code, payload.device_id
    )

    if consume_status == CONSUME_NOT_FOUND:
        # Не личный код привязки — пробуем share-код страницы «Поделиться доступом»
        # (тот же формат, многоразовый, со счётчиком активаций).
        response = await _bind_via_share_code(db, payload, code)
        if response is not None:
            return response
        # И не share-код — последняя попытка: код подписки (remnawave short uuid).
        return await _bind_via_subscription_code(db, payload, code)
    if consume_status == CONSUME_EXPIRED:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Code expired")
    if consume_status == CONSUME_USED:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Code already used")
    if consume_status != CONSUME_OK or subscription is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Code not found")

    subscription = await _refetch_subscription_with_user(db, subscription.id)

    # Атрибуция установки: личный код вводит владелец подписки, поэтому
    # Install Referrer применяем к нему. Share-код (_bind_via_share_code)
    # пропускаем — там устройство привязывает не владелец.
    if subscription.user is not None:
        changed = apply_install_referrer(
            subscription.user, payload.install_referrer
        )
        if apply_app_name(subscription.user, payload.app_name):
            changed = True
        if changed:
            await db.commit()

    return await _attach_device_and_serialize(
        db, subscription, payload.device_id, existing_link, source="binding code"
    )


async def _refetch_subscription_with_user(
    db: AsyncSession, subscription_id: int
) -> Subscription:
    """Перечитывает подписку с прогретым user — он нужен и для атрибуции,
    и для сериализации ответа."""
    result = await db.execute(
        select(Subscription)
        .options(selectinload(Subscription.user))
        .where(Subscription.id == subscription_id)
    )
    subscription = result.scalar_one_or_none()
    if subscription is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found",
        )
    return subscription


async def _serialize_with_devices(
    db: AsyncSession, subscription: Subscription
) -> SubscriptionResponse:
    response = _serialize_subscription(subscription)
    response.connected_devices = await count_device_links(db, subscription.id)
    return response


async def _attach_device_and_serialize(
    db: AsyncSession,
    subscription: Subscription,
    device_id: str,
    existing_link,
    source: str,
) -> SubscriptionResponse:
    """Идемпотентно привязывает устройство к подписке и отдаёт её payload.

    Повторная привязка того же устройства — no-op. Привязка устройства,
    висящего на другой подписке, переносит его. Лимит устройств проверяется
    на ЦЕЛЕВОЙ подписке.
    """
    if existing_link is not None and existing_link.subscription_id == subscription.id:
        await reactivate_device_link(db, existing_link)
        return await _serialize_with_devices(db, subscription)

    # Enforce device limit on the TARGET subscription. The incoming device is
    # not on the target yet (handled above), so the raw count is correct for
    # both fresh binds and rebinds.
    count = await count_device_links(db, subscription.id)
    limit = subscription.device_limit or 1
    if count >= limit:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Device limit exceeded ({count}/{limit})",
        )

    if existing_link is not None:
        logger.info(
            "Rebinding device %s from subscription %s to %s via %s",
            device_id, existing_link.subscription_id, subscription.id, source,
        )
        await rebind_device_link(db, existing_link, subscription.id)
    else:
        await create_device_link(db, subscription.id, device_id)

    return await _serialize_with_devices(db, subscription)


async def _bind_via_subscription_code(
    db: AsyncSession, payload: BindByCodeRequest, code: str
) -> SubscriptionResponse:
    """Привязка устройства по коду подписки (remnawave short uuid / ссылке).

    Так пользователь восстанавливает доступ, имея на руках только ссылку на
    подписку. Статус подписки здесь не проверяем: истёкшую отдаём как есть —
    teleVpn сам увидит actual_status='expired' и выдаст бесплатный фолбэк.
    """
    subscription = await get_subscription_by_short_uuid(db, code)
    if subscription is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Code not found")

    # Install Referrer не применяем: ссылку на подписку легко переслать, и
    # атрибуция установки ушла бы владельцу подписки по чужой установке.
    # app_name — про клиент самого устройства, его сохраняем.
    if subscription.user is not None and apply_app_name(
        subscription.user, payload.app_name
    ):
        await db.commit()

    existing_link = await get_device_link(db, payload.device_id)
    return await _attach_device_and_serialize(
        db, subscription, payload.device_id, existing_link, source="subscription code"
    )


async def _bind_via_share_code(
    db: AsyncSession, payload: BindByCodeRequest, code: str
) -> SubscriptionResponse | None:
    """Привязка устройства по share-коду страницы «Поделиться доступом».

    Отличия от личного кода: код многоразовый (до max_activations), на лимите
    устройств активация НЕ расходуется, повторная привязка того же устройства
    идемпотентна. Ошибки отдаём в тех же формулировках, что личный код, —
    приложение их уже понимает.

    Возвращает None, если такого share-кода нет: вызывающий код попробует
    последний вариант — код подписки.
    """
    subscription, share_status, extra = await activate_share_code(
        db, code, payload.device_id
    )

    if share_status in (ACTIVATE_NOT_FOUND, ACTIVATE_DEAD):
        return None
    if share_status == ACTIVATE_SUB_INACTIVE:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Code expired")
    if share_status == ACTIVATE_LIMIT:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Device limit exceeded ({extra['count']}/{extra['limit']})",
        )
    if share_status != ACTIVATE_OK or subscription is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Code not found")

    subscription = await _refetch_subscription_with_user(db, subscription.id)
    return await _serialize_with_devices(db, subscription)
