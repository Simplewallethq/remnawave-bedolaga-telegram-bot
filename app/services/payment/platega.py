"""Mixin для интеграции платежей Platega."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from importlib import import_module
from typing import Any, Dict, Optional

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.services.payment.common import _record_router_payment
from app.services.payment.return_url import invoice_bot_id, invoice_bot_return_url
from app.services.payment.onepayment_card_alt import (
    CARD_ALT_METADATA_KEY,
    CARD_ALT_PAID_AT_KEY,
    CARD_ALT_SOURCE_KEY,
    is_card_alt_platega_metadata,
)
from app.database.models import PaymentMethod, TransactionType
from app.localization.texts import get_texts
from app.services import renewal_autopay_service
from app.services.platega_service import PlategaService
from app.services.subscription_auto_purchase_service import (
    auto_purchase_saved_cart_after_topup,
)
from app.services.tariff_partial_payment_service import (
    SNAPSHOT_METADATA_KEY,
    build_invoice_checkout_snapshot,
    extract_checkout_snapshot,
)
from app.services.vpn_deposit_bonus_service import vpn_deposit_bonus_service
from app.utils.success_notifications import format_topup_success_message
from app.utils.user_utils import format_referrer_info

logger = logging.getLogger(__name__)


class PlategaPaymentMixin:
    """Логика создания и обработки платежей Platega."""

    _SUCCESS_STATUSES = {"CONFIRMED"}
    _FAILED_STATUSES = {"FAILED", "CANCELED", "EXPIRED"}
    _PENDING_STATUSES = {"PENDING", "INPROGRESS"}
    _SUBSCRIPTION_TERMINAL_STATUSES = {
        "SUBSCRIPTION_CANCELLED",
        "SUBSCRIPTION_FAILED",
    }

    @staticmethod
    def _payload_value(payload: Dict[str, Any], field_name: str) -> tuple[Any, bool]:
        variants = (
            field_name,
            field_name[:1].lower() + field_name[1:],
            field_name.lower(),
        )
        for name in variants:
            if name in payload:
                return payload[name], True
        return None, False

    @classmethod
    def _normalize_webhook_payload(cls, payload: Dict[str, Any]) -> Dict[str, Any]:
        transaction_id, _ = cls._payload_value(payload, "Id")
        status, _ = cls._payload_value(payload, "Status")
        subscription_id, _ = cls._payload_value(payload, "SubscriptionId")
        amount, _ = cls._payload_value(payload, "Amount")
        currency, _ = cls._payload_value(payload, "Currency")
        callback_payload, _ = cls._payload_value(payload, "Payload")
        next_charge_at, has_next_charge_at = cls._payload_value(payload, "NextChargeAt")

        return {
            "transaction_id": str(transaction_id or "").strip(),
            "status": str(status or "").strip().upper(),
            "subscription_id": str(subscription_id or "").strip(),
            "amount": amount,
            "currency": str(currency or "").strip(),
            "payload": callback_payload,
            "next_charge_at": next_charge_at,
            "has_next_charge_at": has_next_charge_at,
        }

    @staticmethod
    def _parse_callback_datetime(value: Any) -> Optional[datetime]:
        if value in (None, ""):
            return None
        try:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except (TypeError, ValueError):
            logger.warning("Некорректная дата callback Platega: %s", value)
            return None

        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed

    @staticmethod
    def _subscription_callback_amount_kopeks(value: Any) -> Optional[int]:
        try:
            amount_rub = Decimal(str(value))
        except (InvalidOperation, TypeError, ValueError):
            return None

        if amount_rub < 0 or amount_rub != amount_rub.to_integral_value():
            return None
        return int(amount_rub) * 100

    @staticmethod
    async def _resolve_platega_user_email(
        db: AsyncSession, user_id: int
    ) -> Optional[str]:
        try:
            payment_module = import_module("app.services.payment_service")
            user = await payment_module.get_user_by_id(db, user_id)
        except Exception as error:  # pragma: no cover - email must not block payment
            logger.warning(
                "Не удалось получить пользователя %s для email Platega: %s",
                user_id,
                error,
            )
            return None
        return PlategaService.build_user_email(user)

    async def create_platega_subscription(
        self,
        db: AsyncSession,
        *,
        user_id: int,
        amount_kopeks: int,
        description: str,
        interval_count: int = 1,
        extra_fields: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        service: Optional[PlategaService] = getattr(self, "platega_service", None)
        if not service or not service.is_configured:
            logger.error("Platega сервис не инициализирован")
            return None

        if amount_kopeks % 100:
            logger.warning("Сумма регулярной подписки должна быть целым числом рублей")
            return None
        if not (
            settings.PLATEGA_MIN_AMOUNT_KOPEKS
            <= amount_kopeks
            <= settings.PLATEGA_MAX_AMOUNT_KOPEKS
        ):
            logger.warning("Сумма регулярной подписки Platega вне допустимых лимитов")
            return None

        payment_module = import_module("app.services.payment_service")
        existing = await payment_module.get_active_platega_subscription_for_user(db, user_id)
        if existing:
            return {"subscription": existing, "already_exists": True}

        # Reserve the unique active slot before calling Platega to prevent two bindings.
        reservation_id = f"pending:{uuid.uuid4()}"
        try:
            subscription = await payment_module.create_platega_subscription(
                db,
                user_id=user_id,
                active_user_id=user_id,
                platega_subscription_id=reservation_id,
                amount_kopeks=amount_kopeks,
                currency=settings.PLATEGA_CURRENCY,
                description=description,
                status="PENDING",
                redirect_url=None,
                extra_fields=extra_fields,
            )
        except IntegrityError:
            await db.rollback()
            existing = await payment_module.get_active_platega_subscription_for_user(
                db, user_id
            )
            if existing:
                return {"subscription": existing, "already_exists": True}
            logger.exception("Не удалось зарезервировать регулярную подписку Platega")
            return None

        try:
            response = await service.create_subscription(
                amount=amount_kopeks // 100,
                currency=settings.PLATEGA_CURRENCY,
                description=description,
                user_email=await self._resolve_platega_user_email(db, user_id),
                interval_count=interval_count,
            )
        except Exception as error:  # pragma: no cover - network errors
            logger.exception("Ошибка создания регулярной подписки Platega: %s", error)
            response = None

        provider_id = str((response or {}).get("transactionId") or "").strip()
        redirect_url = (response or {}).get("redirect")
        if not provider_id or not redirect_url:
            await payment_module.update_platega_subscription(
                db,
                subscription=subscription,
                status="SUBSCRIPTION_FAILED",
                last_callback_payload=response,
                set_active_user_id=True,
                active_user_id=None,
            )
            logger.error("Platega вернул неполный ответ при создании подписки")
            return None

        status = str(response.get("status") or "PENDING").upper()
        subscription = await payment_module.update_platega_subscription(
            db,
            subscription=subscription,
            platega_subscription_id=provider_id,
            set_platega_subscription_id=True,
            redirect_url=str(redirect_url),
            set_redirect_url=True,
            status=status,
            last_callback_payload=response,
        )

        return {
            "subscription": subscription,
            "subscription_id": provider_id,
            "redirect_url": redirect_url,
            "status": status,
            "already_exists": False,
        }

    async def cancel_platega_subscription(
        self,
        db: AsyncSession,
        *,
        subscription_id: int,
        user_id: int,
    ) -> Optional[Dict[str, Any]]:
        payment_module = import_module("app.services.payment_service")
        subscription = await payment_module.get_platega_subscription_by_id_for_update(
            db, subscription_id
        )
        if not subscription or subscription.user_id != user_id:
            return None
        if subscription.status == "SUBSCRIPTION_CANCELLED":
            return {"subscription": subscription, "already_cancelled": True}

        service: Optional[PlategaService] = getattr(self, "platega_service", None)
        if not service or not service.is_configured:
            logger.error("Platega сервис не инициализирован")
            return None

        try:
            response = await service.cancel_subscription(subscription.platega_subscription_id)
        except Exception as error:  # pragma: no cover - network errors
            logger.exception("Ошибка отмены регулярной подписки Platega: %s", error)
            return None

        if not response:
            return None

        subscription = await payment_module.update_platega_subscription(
            db,
            subscription=subscription,
            status="SUBSCRIPTION_CANCELLED",
            last_callback_payload=response,
            cancelled_at=datetime.utcnow(),
            set_cancelled_at=True,
            active_user_id=None,
            set_active_user_id=True,
        )
        return {"subscription": subscription, "already_cancelled": False}

    async def create_platega_payment(
        self,
        db: AsyncSession,
        *,
        user_id: int,
        amount_kopeks: int,
        description: str,
        language: str,
        payment_method_code: int,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        service: Optional[PlategaService] = getattr(self, "platega_service", None)
        if not service or not service.is_configured:
            logger.error("Platega сервис не инициализирован")
            return None

        is_vpn_bonus = vpn_deposit_bonus_service.is_campaign_metadata(metadata)
        if amount_kopeks < settings.PLATEGA_MIN_AMOUNT_KOPEKS and not is_vpn_bonus:
            logger.warning(
                "Сумма Platega меньше минимальной: %s < %s",
                amount_kopeks,
                settings.PLATEGA_MIN_AMOUNT_KOPEKS,
            )
            return None

        if amount_kopeks > settings.PLATEGA_MAX_AMOUNT_KOPEKS:
            logger.warning(
                "Сумма Platega больше максимальной: %s > %s",
                amount_kopeks,
                settings.PLATEGA_MAX_AMOUNT_KOPEKS,
            )
            return None

        correlation_id = uuid.uuid4().hex
        payload_token = f"platega:{correlation_id}"
        bot_return_url = await invoice_bot_return_url(invoice_bot_id(metadata))
        return_url = bot_return_url or settings.get_platega_return_url()
        failed_url = bot_return_url or settings.get_platega_failed_url()

        amount_value = amount_kopeks / 100

        try:
            response = await service.create_payment(
                payment_method=payment_method_code,
                amount=amount_value,
                currency=settings.PLATEGA_CURRENCY,
                description=description,
                return_url=return_url,
                failed_url=failed_url,
                payload=payload_token,
                user_email=await self._resolve_platega_user_email(db, user_id),
            )
        except Exception as error:  # pragma: no cover - network errors
            logger.exception("Ошибка Platega при создании платежа: %s", error)
            return None

        if not response:
            logger.error("Platega вернул пустой ответ при создании платежа")
            return None

        transaction_id = response.get("transactionId") or response.get("id")
        redirect_url = response.get("redirect")
        status = str(response.get("status") or "PENDING").upper()
        expires_at = PlategaService.parse_expires_at(response.get("expiresIn"))

        metadata = {
            "raw_response": response,
            "language": language,
            "selected_method": payment_method_code,
            **(metadata or {}),
        }
        snapshot = await build_invoice_checkout_snapshot(user_id, amount_kopeks)
        if snapshot:
            metadata[SNAPSHOT_METADATA_KEY] = snapshot

        payment_module = import_module("app.services.payment_service")

        payment = await payment_module.create_platega_payment(
            db,
            user_id=user_id,
            amount_kopeks=amount_kopeks,
            currency=settings.PLATEGA_CURRENCY,
            description=description,
            status=status,
            payment_method_code=payment_method_code,
            correlation_id=correlation_id,
            platega_transaction_id=transaction_id,
            redirect_url=redirect_url,
            return_url=return_url,
            failed_url=failed_url,
            payload=payload_token,
            metadata=metadata,
            expires_at=expires_at,
        )

        logger.info(
            "Создан Platega платеж %s для пользователя %s (метод %s, сумма %s₽)",
            transaction_id or payment.id,
            user_id,
            payment_method_code,
            amount_value,
        )

        return {
            "local_payment_id": payment.id,
            "transaction_id": transaction_id,
            "redirect_url": redirect_url,
            "status": status,
            "expires_at": expires_at,
            "correlation_id": correlation_id,
            "payload": payload_token,
        }

    async def create_platega_universal_payment(
        self,
        db: AsyncSession,
        *,
        user_id: int,
        amount_kopeks: int,
        description: str,
        language: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Создаёт платёж Platega без выбора метода — пользователь выбирает на странице Platega."""

        service: Optional[PlategaService] = getattr(self, "platega_service", None)
        if not service or not service.is_configured:
            logger.error("Platega сервис не инициализирован")
            return None

        is_vpn_bonus = vpn_deposit_bonus_service.is_campaign_metadata(metadata)
        if amount_kopeks < settings.PLATEGA_MIN_AMOUNT_KOPEKS and not is_vpn_bonus:
            logger.warning(
                "Сумма Platega меньше минимальной: %s < %s",
                amount_kopeks,
                settings.PLATEGA_MIN_AMOUNT_KOPEKS,
            )
            return None

        if amount_kopeks > settings.PLATEGA_MAX_AMOUNT_KOPEKS:
            logger.warning(
                "Сумма Platega больше максимальной: %s > %s",
                amount_kopeks,
                settings.PLATEGA_MAX_AMOUNT_KOPEKS,
            )
            return None

        correlation_id = uuid.uuid4().hex
        payload_token = f"platega:{correlation_id}"
        bot_return_url = await invoice_bot_return_url(invoice_bot_id(metadata))
        return_url = bot_return_url or settings.get_platega_return_url()
        failed_url = bot_return_url or settings.get_platega_failed_url()

        amount_value = amount_kopeks / 100

        try:
            response = await service.create_payment_universal(
                amount=amount_value,
                currency=settings.PLATEGA_CURRENCY,
                description=description,
                return_url=return_url,
                failed_url=failed_url,
                payload=payload_token,
                user_email=await self._resolve_platega_user_email(db, user_id),
            )
        except Exception as error:  # pragma: no cover - network errors
            logger.exception("Ошибка Platega при создании универсального платежа: %s", error)
            return None

        if not response:
            logger.error("Platega вернул пустой ответ при создании универсального платежа")
            return None

        transaction_id = response.get("transactionId") or response.get("id")
        redirect_url = response.get("url") or response.get("redirect")
        status = str(response.get("status") or "PENDING").upper()
        expires_at = PlategaService.parse_expires_at(response.get("expiresIn"))

        metadata = {
            "raw_response": response,
            "language": language,
            "selected_method": "universal",
            **(metadata or {}),
        }
        snapshot = await build_invoice_checkout_snapshot(user_id, amount_kopeks)
        if snapshot:
            metadata[SNAPSHOT_METADATA_KEY] = snapshot

        payment_module = import_module("app.services.payment_service")

        payment = await payment_module.create_platega_payment(
            db,
            user_id=user_id,
            amount_kopeks=amount_kopeks,
            currency=settings.PLATEGA_CURRENCY,
            description=description,
            status=status,
            payment_method_code=0,
            correlation_id=correlation_id,
            platega_transaction_id=transaction_id,
            redirect_url=redirect_url,
            return_url=return_url,
            failed_url=failed_url,
            payload=payload_token,
            metadata=metadata,
            expires_at=expires_at,
        )

        logger.info(
            "Создан универсальный Platega платеж %s для пользователя %s (сумма %s₽)",
            transaction_id or payment.id,
            user_id,
            amount_value,
        )

        return {
            "local_payment_id": payment.id,
            "transaction_id": transaction_id,
            "redirect_url": redirect_url,
            "status": status,
            "expires_at": expires_at,
            "correlation_id": correlation_id,
            "payload": payload_token,
        }

    async def process_platega_webhook(
        self,
        db: AsyncSession,
        payload: Dict[str, Any],
    ) -> bool:
        normalized = self._normalize_webhook_payload(payload)
        if normalized["subscription_id"]:
            return await self._process_platega_subscription_webhook(
                db, payload, normalized
            )
        return await self._process_regular_platega_webhook(db, payload, normalized)

    async def _process_regular_platega_webhook(
        self,
        db: AsyncSession,
        payload: Dict[str, Any],
        normalized: Dict[str, Any],
    ) -> bool:
        payment_module = import_module("app.services.payment_service")

        transaction_id = normalized["transaction_id"]
        payload_token = normalized["payload"]

        payment = None
        if transaction_id:
            payment = await payment_module.get_platega_payment_by_transaction_id(
                db, transaction_id
            )
        if not payment and payload_token:
            payment = await payment_module.get_platega_payment_by_correlation_id(
                db, str(payload_token).replace("platega:", "")
            )

        if not payment:
            logger.warning("Platega webhook: платеж не найден (id=%s)", transaction_id)
            return False

        status_raw = normalized["status"]
        if not status_raw:
            logger.warning("Platega webhook без статуса для платежа %s", payment.id)
            return False

        update_kwargs = {
            "status": status_raw,
            "callback_payload": payload,
        }

        if transaction_id:
            update_kwargs["platega_transaction_id"] = transaction_id

        if status_raw in self._SUCCESS_STATUSES:
            if payment.is_paid:
                logger.info(
                    "Platega платеж %s уже помечен как оплачен", payment.correlation_id
                )
                await payment_module.update_platega_payment(
                    db,
                    payment=payment,
                    **update_kwargs,
                    is_paid=True,
                )
                return True

            payment = await payment_module.update_platega_payment(
                db,
                payment=payment,
                **update_kwargs,
            )
            await self._finalize_platega_payment(db, payment, payload)
            return True

        if status_raw in self._FAILED_STATUSES:
            await payment_module.update_platega_payment(
                db,
                payment=payment,
                **update_kwargs,
                is_paid=False,
            )
            logger.info(
                "Platega платеж %s перешёл в статус %s", payment.correlation_id, status_raw
            )
            return True

        await payment_module.update_platega_payment(
            db,
            payment=payment,
            **update_kwargs,
        )
        return True

    async def _process_platega_subscription_webhook(
        self,
        db: AsyncSession,
        payload: Dict[str, Any],
        normalized: Dict[str, Any],
    ) -> bool:
        payment_module = import_module("app.services.payment_service")
        subscription_id = normalized["subscription_id"]
        transaction_id = normalized["transaction_id"]
        status_raw = normalized["status"]

        if not transaction_id or not status_raw:
            logger.warning("Некорректный callback регулярной подписки Platega")
            return False

        subscription = (
            await payment_module.get_platega_subscription_by_provider_id_for_update(
                db, subscription_id
            )
        )
        if not subscription:
            logger.warning(
                "Platega callback: регулярная подписка не найдена (id=%s)",
                subscription_id,
            )
            return False

        # The user cancelled this setup locally. A delayed provider callback must
        # not revive its slot or credit a charge after the cancellation request.
        if getattr(subscription, "status", None) == "SUBSCRIPTION_CANCELLED":
            logger.info(
                "Игнорируется callback отменённой регулярной подписки Platega %s",
                subscription_id,
            )
            return True

        is_status_callback = (
            status_raw.startswith("SUBSCRIPTION_")
            or transaction_id == subscription_id
        )
        next_charge_at = self._parse_callback_datetime(normalized["next_charge_at"])

        if is_status_callback:
            if status_raw == "CANCELED":
                status_raw = "SUBSCRIPTION_CANCELLED"

            if status_raw not in {
                "SUBSCRIPTION_ACTIVATED",
                "SUBSCRIPTION_PAST_DUE",
                "SUBSCRIPTION_CANCELLED",
                "SUBSCRIPTION_FAILED",
            }:
                logger.warning(
                    "Неизвестный статус регулярной подписки Platega: %s", status_raw
                )
                return False

            is_terminal = status_raw in self._SUBSCRIPTION_TERMINAL_STATUSES
            await payment_module.update_platega_subscription(
                db,
                subscription=subscription,
                status=status_raw,
                last_callback_payload=payload,
                next_charge_at=next_charge_at,
                set_next_charge_at=normalized["has_next_charge_at"],
                cancelled_at=datetime.utcnow() if status_raw == "SUBSCRIPTION_CANCELLED" else None,
                set_cancelled_at=status_raw == "SUBSCRIPTION_CANCELLED",
                active_user_id=None if is_terminal else subscription.user_id,
                set_active_user_id=True,
            )
            await renewal_autopay_service.handle_status_change(subscription, status_raw)
            return True

        amount_kopeks = self._subscription_callback_amount_kopeks(normalized["amount"])
        if amount_kopeks is None:
            logger.warning(
                "Некорректная сумма регулярного списания Platega %s для подписки %s",
                normalized["amount"],
                subscription_id,
            )
            return False

        currency = normalized["currency"] or settings.PLATEGA_CURRENCY
        payment = await payment_module.get_or_create_platega_subscription_charge(
            db,
            subscription_id=subscription.id,
            user_id=subscription.user_id,
            platega_transaction_id=transaction_id,
            amount_kopeks=amount_kopeks,
            currency=currency,
            description=subscription.description,
            status=status_raw,
            callback_payload=payload,
        )

        payment = await payment_module.get_platega_payment_by_id_for_update(db, payment.id)
        if not payment:
            logger.error("Не удалось заблокировать регулярное списание Platega %s", transaction_id)
            return False

        if status_raw in self._SUCCESS_STATUSES:
            if payment.is_paid:
                return True

            payment = await payment_module.update_platega_payment(
                db,
                payment=payment,
                status=status_raw,
                callback_payload=payload,
            )
            await payment_module.update_platega_subscription(
                db,
                subscription=subscription,
                status="SUBSCRIPTION_ACTIVATED",
                last_callback_payload=payload,
                next_charge_at=next_charge_at,
                set_next_charge_at=normalized["has_next_charge_at"],
                active_user_id=subscription.user_id,
                set_active_user_id=True,
            )
            await self._finalize_platega_payment(db, payment, payload)
            return True

        if status_raw == "CANCELED":
            await payment_module.update_platega_payment(
                db,
                payment=payment,
                status=status_raw,
                callback_payload=payload,
                is_paid=False,
            )
            await payment_module.update_platega_subscription(
                db,
                subscription=subscription,
                status="SUBSCRIPTION_PAST_DUE",
                last_callback_payload=payload,
                next_charge_at=None,
                set_next_charge_at=True,
                active_user_id=None,
                set_active_user_id=True,
            )
            try:
                await renewal_autopay_service.handle_failed_charge(
                    db, subscription, bot=getattr(self, "bot", None)
                )
            except Exception as error:  # pragma: no cover - уведомление не критично
                logger.error("Ошибка обработки отказа автоплатежа на продлении: %s", error)
            return True

        if status_raw not in {"PENDING", "CHARGEBACKED"}:
            logger.warning(
                "Неизвестный статус списания регулярной подписки Platega: %s",
                status_raw,
            )
            return False

        await payment_module.update_platega_payment(
            db,
            payment=payment,
            status=status_raw,
            callback_payload=payload,
            is_paid=False,
        )
        await payment_module.update_platega_subscription(
            db,
            subscription=subscription,
            last_callback_payload=payload,
            next_charge_at=next_charge_at,
            set_next_charge_at=normalized["has_next_charge_at"],
        )
        return True

    async def get_platega_payment_status(
        self,
        db: AsyncSession,
        local_payment_id: int,
    ) -> Optional[Dict[str, Any]]:
        payment_module = import_module("app.services.payment_service")
        payment = await payment_module.get_platega_payment_by_id(db, local_payment_id)
        if not payment:
            return None

        service: Optional[PlategaService] = getattr(self, "platega_service", None)
        remote_status: Optional[str] = None
        remote_payload: Optional[Dict[str, Any]] = None

        if service and payment.platega_transaction_id:
            try:
                remote_payload = await service.get_transaction(
                    payment.platega_transaction_id
                )
            except Exception as error:  # pragma: no cover - network errors
                logger.error(
                    "Ошибка Platega при получении транзакции %s: %s",
                    payment.platega_transaction_id,
                    error,
                )

        if remote_payload:
            remote_status = str(remote_payload.get("status") or "").upper()
            if remote_status and remote_status != payment.status:
                await payment_module.update_platega_payment(
                    db,
                    payment=payment,
                    status=remote_status,
                    metadata={
                        **(getattr(payment, "metadata_json", {}) or {}),
                        "remote_status": remote_payload,
                    },
                )
                payment = await payment_module.get_platega_payment_by_id(db, local_payment_id)

            if (
                remote_status in self._SUCCESS_STATUSES
                and not payment.is_paid
            ):
                payment = await payment_module.update_platega_payment(
                    db,
                    payment=payment,
                    status=remote_status,
                    callback_payload=remote_payload,
                )
                await self._finalize_platega_payment(db, payment, remote_payload)

        return {
            "payment": payment,
            "status": payment.status,
            "is_paid": payment.is_paid,
            "remote": remote_payload,
        }

    async def _settle_onepayment_card_alt(
        self,
        db: AsyncSession,
        payment: Any,
        *,
        transaction: Any,
        paid_at: Optional[datetime],
    ) -> None:
        """Карточный счёт с СБП-счёта 1Payment оплачен — отмечаем исходный счёт.

        Исходный счёт 1Payment остаётся в INIT/PENDING (провайдер о нём ничего не
        знает), но в metadata получает card_alt_paid_at: для аналитики это не
        брошенный счёт, а оплаченный другим способом. Журнал роутера закрываем
        как оплату выданного им счёта — пользователь заплатил именно с этого
        экрана. Никогда не бросает исключений: деньги уже зачислены.
        """
        metadata = getattr(payment, "metadata_json", None) or {}
        if not is_card_alt_platega_metadata(metadata):
            return
        source_id = metadata.get(CARD_ALT_SOURCE_KEY)
        if not source_id:
            return

        payment_module = import_module("app.services.payment_service")
        try:
            source = await payment_module.get_onepayment_payment_by_id(db, int(source_id))
            if source is None:
                logger.warning(
                    "Platega %s: исходный счёт 1Payment #%s не найден",
                    payment.correlation_id,
                    source_id,
                )
                return

            source_metadata = dict(getattr(source, "metadata_json", {}) or {})
            if source_metadata.get(CARD_ALT_PAID_AT_KEY):
                return

            settled_at = (paid_at or datetime.utcnow()).isoformat()
            block = dict(source_metadata.get(CARD_ALT_METADATA_KEY) or {})
            block["platega_payment_id"] = payment.id
            block["paid_at"] = settled_at
            source_metadata[CARD_ALT_METADATA_KEY] = block
            source_metadata[CARD_ALT_PAID_AT_KEY] = settled_at
            # Сообщение со счётом уже удалено финализацией Platega.
            source_metadata.pop("invoice_message", None)
            await payment_module.update_onepayment_payment(
                db, source, metadata=source_metadata
            )

            from app.services.payment_gateway_router import payment_gateway_router

            await payment_gateway_router.record_payment(
                db,
                gateway="onepayment",
                local_payment_id=source.id,
                transaction_id=getattr(transaction, "id", None),
                amount_kopeks=payment.amount_kopeks,
                paid_at=paid_at,
            )
            logger.info(
                "1Payment #%s оплачен разово через Platega %s",
                source.id,
                payment.correlation_id,
            )
        except Exception as error:  # pragma: no cover - диагностический лог
            logger.warning(
                "Не удалось отметить разовую оплату для счёта 1Payment #%s: %s",
                source_id,
                error,
            )

    async def _finalize_platega_payment(
        self,
        db: AsyncSession,
        payment: Any,
        payload: Optional[Dict[str, Any]],
    ) -> Any:
        payment_module = import_module("app.services.payment_service")

        metadata = dict(getattr(payment, "metadata_json", {}) or {})
        if payload is not None:
            metadata["webhook"] = payload

        paid_at = None
        if isinstance(payload, dict):
            paid_at_raw = payload.get("paidAt") or payload.get("confirmedAt")
            if paid_at_raw:
                try:
                    paid_at = datetime.fromisoformat(str(paid_at_raw))
                except ValueError:
                    paid_at = None

        payment = await payment_module.update_platega_payment(
            db,
            payment=payment,
            status="CONFIRMED",
            is_paid=True,
            paid_at=paid_at,
            metadata=metadata,
            callback_payload=payload,
        )

        locked_payment = await payment_module.get_platega_payment_by_id_for_update(
            db, payment.id
        )
        if locked_payment:
            payment = locked_payment

        metadata = dict(getattr(payment, "metadata_json", {}) or {})
        balance_already_credited = bool(metadata.get("balance_credited"))

        invoice_message = metadata.get("invoice_message") or {}
        if getattr(self, "bot", None):
            chat_id = invoice_message.get("chat_id")
            message_id = invoice_message.get("message_id")
            if chat_id and message_id:
                try:
                    await self.bot.delete_message(chat_id, message_id)
                except Exception as delete_error:  # pragma: no cover - depends on bot rights
                    logger.warning(
                        "Не удалось удалить Platega счёт %s: %s",
                        message_id,
                        delete_error,
                    )
                else:
                    metadata.pop("invoice_message", None)

        if payment.transaction_id:
            logger.info(
                "Platega платеж %s уже связан с транзакцией %s",
                payment.correlation_id,
                payment.transaction_id,
            )
            return payment

        user = await payment_module.get_user_by_id(db, payment.user_id)
        if not user:
            logger.error("Пользователь %s не найден для Platega", payment.user_id)
            return payment

        # Убеждаемся, что промогруппы загружены в асинхронном контексте,
        # чтобы избежать попыток ленивой загрузки без greenlet
        await db.refresh(user, attribute_names=["promo_group", "user_promo_groups"])
        for user_promo_group in getattr(user, "user_promo_groups", []):
            await db.refresh(user_promo_group, attribute_names=["promo_group"])

        promo_group = user.get_primary_promo_group()
        subscription = getattr(user, "subscription", None)
        referrer_info = format_referrer_info(user)

        transaction_external_id = (
            str(payload.get("id") or payload.get("Id"))
            if isinstance(payload, dict) and (payload.get("id") or payload.get("Id"))
            else payment.platega_transaction_id
        )

        existing_transaction = None
        if transaction_external_id:
            existing_transaction = await payment_module.get_transaction_by_external_id(
                db,
                transaction_external_id,
                PaymentMethod.PLATEGA,
            )

        platega_name = settings.get_platega_display_name()
        method_display = settings.get_platega_method_display_name(payment.payment_method_code)
        bonus_metadata = vpn_deposit_bonus_service.extract_payment_metadata(payment)
        bonus_decision = await vpn_deposit_bonus_service.resolve_payment_decision(
            db,
            user_id=payment.user_id,
            payment_amount_kopeks=payment.amount_kopeks,
            metadata=bonus_metadata,
        )
        credit_amount_kopeks = (
            bonus_decision.credit_amount_kopeks
            if bonus_decision.is_campaign_payment
            else payment.amount_kopeks
        )
        referral_amount_kopeks = (
            bonus_decision.referral_amount_kopeks
            if bonus_decision.is_campaign_payment
            else credit_amount_kopeks
        )
        description = (
            f"Пополнение через {platega_name} ({method_display})"
            if method_display
            else f"Пополнение через {platega_name}"
        )
        if bonus_decision.is_campaign_payment and not bonus_decision.is_duplicate:
            description = "Бонус за первое подключение VPN: оплачено 10₽, начислено 100₽"

        transaction = existing_transaction
        created_transaction = False

        if not transaction:
            transaction = await payment_module.create_transaction(
                db,
                user_id=payment.user_id,
                type=TransactionType.DEPOSIT,
                amount_kopeks=credit_amount_kopeks,
                description=description,
                payment_method=PaymentMethod.PLATEGA,
                external_id=transaction_external_id or payment.correlation_id,
                is_completed=True,
            )
            created_transaction = True

        await payment_module.link_platega_payment_to_transaction(
            db, payment=payment, transaction_id=transaction.id
        )

        should_credit_balance = created_transaction or not balance_already_credited

        if not should_credit_balance:
            logger.info(
                "Platega платеж %s уже зачислил баланс ранее",
                payment.correlation_id,
            )
            return payment

        old_balance = user.balance_kopeks
        was_first_topup = not user.has_made_first_topup

        user.balance_kopeks += credit_amount_kopeks
        user.updated_at = datetime.utcnow()
        await db.commit()
        await db.refresh(user)
        topup_status = "🆕 Первое пополнение" if was_first_topup else "🔄 Пополнение"

        await _record_router_payment(
            db,
            gateway="platega",
            payment=payment,
            transaction=transaction,
            amount_kopeks=credit_amount_kopeks,
        )

        try:
            from app.services.referral_service import process_referral_topup

            await process_referral_topup(
                db,
                user.id,
                referral_amount_kopeks,
                getattr(self, "bot", None),
            )
        except Exception as error:
            logger.error("Ошибка обработки реферального пополнения Platega: %s", error)

        if was_first_topup and not user.has_made_first_topup:
            user.has_made_first_topup = True
            await db.commit()
            await db.refresh(user)

        if getattr(self, "bot", None):
            try:
                from app.services.admin_notification_service import AdminNotificationService

                notification_service = AdminNotificationService(self.bot)
                await notification_service.send_balance_topup_notification(
                    user,
                    transaction,
                    old_balance,
                    topup_status=topup_status,
                    referrer_info=referrer_info,
                    subscription=subscription,
                    promo_group=promo_group,
                    db=db,
                )
            except Exception as error:
                logger.error("Ошибка отправки админ уведомления Platega: %s", error)

        method_title = settings.get_platega_method_display_title(payment.payment_method_code)

        # Списание автоплатежа на продлении: продлеваем тариф по закреплённой
        # цене, корзину и обычные уведомления о пополнении не трогаем.
        renewal_autopay_handled = False
        try:
            renewal_autopay_handled = await renewal_autopay_service.handle_paid_charge(
                db, user, payment, bot=getattr(self, "bot", None)
            )
        except Exception as error:
            logger.error(
                "Ошибка продления по автоплатежу Platega для пользователя %s: %s",
                payment.user_id,
                error,
                exc_info=True,
            )

        # Сначала пробуем автопокупку
        auto_purchase_success = False
        try:
            from app.services.user_cart_service import user_cart_service

            checkout_snapshot = extract_checkout_snapshot(payment)
            has_saved_cart = await user_cart_service.has_user_cart(user.id)

            if bonus_decision.is_campaign_payment and not bonus_decision.is_duplicate:
                has_saved_cart = False
                checkout_snapshot = None
            if renewal_autopay_handled:
                has_saved_cart = False
                checkout_snapshot = None

            if has_saved_cart or checkout_snapshot:
                try:
                    auto_purchase_success = await auto_purchase_saved_cart_after_topup(
                        db,
                        user,
                        bot=getattr(self, "bot", None),
                        checkout_snapshot=checkout_snapshot,
                    )
                except Exception as auto_error:
                    logger.error(
                        "Ошибка автоматической покупки подписки для пользователя %s: %s",
                        user.id,
                        auto_error,
                        exc_info=True,
                    )

                if auto_purchase_success:
                    has_saved_cart = False
        except Exception as error:
            logger.error(
                "Ошибка при работе с сохраненной корзиной для пользователя %s: %s",
                payment.user_id,
                error,
                exc_info=True,
            )

        # Уведомление пользователю только если автопокупка не сработала
        if (
            not auto_purchase_success
            and not renewal_autopay_handled
            and getattr(self, "bot", None)
        ):
            try:
                if bonus_decision.is_campaign_payment and not bonus_decision.is_duplicate:
                    await vpn_deposit_bonus_service.send_success_message(self.bot, user)
                elif has_saved_cart:
                    texts = get_texts(user.language)
                    keyboard = InlineKeyboardMarkup(
                        inline_keyboard=[
                            [
                                InlineKeyboardButton(
                                    text=texts.RETURN_TO_SUBSCRIPTION_CHECKOUT,
                                    callback_data="return_to_saved_cart",
                                )
                            ],
                            [
                                InlineKeyboardButton(
                                    text=texts.t("MY_BALANCE_BUTTON", "💰 Мой баланс"),
                                    callback_data="menu_balance",
                                )
                            ],
                            [
                                InlineKeyboardButton(
                                    text=texts.t("MAIN_MENU_BUTTON", "🏠 Главное меню"),
                                    callback_data="back_to_menu",
                                )
                            ],
                        ]
                    )
                    await self.bot.send_message(
                        user.telegram_id,
                        texts.t(
                            "PLATEGA_TOPUP_SUCCESS_WITH_CART",
                            "✅ Платёж прошёл\n\nБаланс пополнен на {amount}. Продолжите оформление подписки.",
                        ).format(amount=settings.format_price(credit_amount_kopeks)),
                        parse_mode="HTML",
                        reply_markup=keyboard,
                    )
                else:
                    keyboard = await self.build_topup_success_keyboard(user)
                    await self.bot.send_message(
                        user.telegram_id,
                        format_topup_success_message(settings.format_price(credit_amount_kopeks)),
                        parse_mode="HTML",
                        reply_markup=keyboard,
                    )
            except Exception as error:
                logger.error("Ошибка отправки уведомления пользователю Platega: %s", error)

        await vpn_deposit_bonus_service.record_payment_processed(
            db,
            user=user,
            transaction=transaction,
            decision=bonus_decision,
            provider="platega",
        )

        metadata["balance_change"] = {
            "old_balance": old_balance,
            "new_balance": user.balance_kopeks,
            "credited_at": datetime.utcnow().isoformat(),
            "credited_amount_kopeks": credit_amount_kopeks,
        }
        metadata["balance_credited"] = True

        await payment_module.update_platega_payment(
            db,
            payment=payment,
            metadata=metadata,
        )

        await self._settle_onepayment_card_alt(
            db, payment, transaction=transaction, paid_at=paid_at
        )

        logger.info(
            "✅ Обработан Platega платеж %s для пользователя %s",
            payment.correlation_id,
            payment.user_id,
        )

        return payment
