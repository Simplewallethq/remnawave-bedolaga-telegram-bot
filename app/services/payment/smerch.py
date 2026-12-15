"""Создание и атомарное зачисление счетов Smerch, уведомления в боте счёта."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.branding.context import brand_scope
from app.config import settings
from app.database.models import (
    SmerchPayment,
    PaymentMethod,
    TransactionType,
    Transaction,
    User,
    UserStatus,
)
from app.services.smerch_service import SmerchService, SmerchAPIError
from app.database.crud import smerch as payment_module
from app.services.payment.common import _record_router_payment
from app.services.subscription_auto_purchase_service import (
    auto_purchase_saved_cart_after_topup,
)
from app.services.tariff_partial_payment_service import (
    SNAPSHOT_METADATA_KEY,
    build_invoice_checkout_snapshot,
    extract_checkout_snapshot,
)
from app.utils.bot_registry import bot_for_user, get_bot_instance
from app.utils.success_notifications import format_topup_success_message
from app.utils.user_utils import format_referrer_info

logger = logging.getLogger(__name__)

GATEWAY = "smerch"


class SmerchPaymentMixin:
    """Счета СБП Smerch. Выдача ограничена ботами; старые счета обрабатываются всегда."""

    def _smerch_payment_bot(self, payment: Any, user: Any) -> tuple:
        """(бот, bot_id бренда) для сообщений по счёту: бот, где выставлен счёт,
        иначе бот регистрации пользователя, иначе основной."""
        base = getattr(self, "bot", None)
        if base is None:
            return None, None
        router_meta = (getattr(payment, "metadata_json", None) or {}).get(
            "payment_router"
        ) or {}
        bot_id = router_meta.get("bot_id")
        invoice_bot = get_bot_instance(bot_id)
        if invoice_bot is not None:
            return invoice_bot, bot_id
        return bot_for_user(user, base), getattr(user, "bot_id", None)

    async def create_smerch_payment(
        self,
        db: AsyncSession,
        user_id: int,
        amount_kopeks: int,
        description: str,
        *,
        language: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> Optional[Dict[str, Any]]:
        router_meta = (metadata or {}).get("payment_router") or {}
        bot_id = router_meta.get("bot_id")
        if not settings.is_smerch_enabled() or not settings.is_smerch_bot_allowed(
            bot_id
        ):
            return None
        service = SmerchService()
        user = await db.get(User, user_id)
        if not user:
            return None
        # Telegram ID стабилен; не используем username, который может смениться.
        payer_id = f"tg{user.telegram_id}" if user.telegram_id else f"user{user.id}"
        invoice_bot = get_bot_instance(bot_id)
        return_url = None
        if invoice_bot:
            me = await invoice_bot.get_me()
            if me.username:
                return_url = f"https://t.me/{me.username}"

        if amount_kopeks < settings.SMERCH_MIN_AMOUNT_KOPEKS:
            logger.warning(
                "Сумма Smerch меньше минимальной: %s < %s",
                amount_kopeks,
                settings.SMERCH_MIN_AMOUNT_KOPEKS,
            )
            return None
        if amount_kopeks > settings.SMERCH_MAX_AMOUNT_KOPEKS:
            logger.warning(
                "Сумма Smerch больше максимальной: %s > %s",
                amount_kopeks,
                settings.SMERCH_MAX_AMOUNT_KOPEKS,
            )
            return None

        order_id = f"smerch_{user_id}_{uuid.uuid4().hex[:12]}"

        try:
            response = await service.create_invoice(
                amount_kopeks=amount_kopeks,
                order_id=order_id,
                description=description,
                user_id=payer_id,
                return_url=return_url,
            )
        except SmerchAPIError as error:
            logger.error("Ошибка создания Smerch инвойса: %s", error)
            return None
        except Exception as error:  # pragma: no cover - safety net
            logger.exception(
                "Непредвиденная ошибка при создании Smerch инвойса: %s", error
            )
            return None

        invoice_id = response.get("uuid")
        payment_url = response.get("payment_url")
        if not invoice_id or not payment_url:
            logger.error("Smerch не вернула uuid или ссылку оплаты")
            return None

        if (
            type(response.get("amount")) is not int
            or response["amount"] != amount_kopeks
            or response.get("currency") != "RUB"
            or response.get("external_id") != order_id
        ):
            logger.error(
                "Smerch: реквизиты созданного счёта не совпали с запросом %s", order_id
            )
            return None
        expires_at = None
        if response.get("expires_at"):
            expires_at = datetime.fromisoformat(
                response["expires_at"].replace("Z", "+00:00")
            )
            if expires_at.tzinfo:
                from datetime import timezone

                expires_at = expires_at.astimezone(timezone.utc).replace(tzinfo=None)

        payment_metadata: Dict[str, Any] = {
            "response": response,
            "language": language or settings.DEFAULT_LANGUAGE,
            **(metadata or {}),
        }
        snapshot = await build_invoice_checkout_snapshot(user_id, amount_kopeks)
        if snapshot:
            payment_metadata[SNAPSHOT_METADATA_KEY] = snapshot

        local_payment = await payment_module.create_smerch_payment(
            db,
            user_id=user_id,
            order_id=order_id,
            invoice_id=str(invoice_id),
            amount_kopeks=amount_kopeks,
            description=description,
            status=SmerchPayment.STATUS_PENDING,
            url=payment_url,
            metadata=payment_metadata,
            expires_at=expires_at,
        )

        return {
            "local_payment_id": local_payment.id,
            "invoice_id": str(invoice_id),
            "payment_url": payment_url,
            "order_id": order_id,
            "status": local_payment.status,
            "expires_at": expires_at,
        }

    # ------------------------------------------------------------------ вебхук

    async def process_smerch_webhook(
        self,
        db: AsyncSession,
        payload: Dict[str, Any],
    ) -> bool:
        """Подпись уже проверена роутом. False — платёж не наш / не найден."""

        if payload.get("event") != "transaction.status_updated":
            return True
        remote = payload.get("transaction")
        if not isinstance(remote, dict):
            return False
        invoice_id = str(remote.get("uuid") or "")
        order_id = str(remote.get("external_id") or "")
        payment = await payment_module.get_smerch_payment_by_invoice_id(db, invoice_id)
        if not payment and order_id:
            payment = await payment_module.get_smerch_payment_by_order_id(db, order_id)
        if not payment:
            # Тестовые/чужие события не должны бесконечно ретраиться.
            return not order_id.startswith("smerch_")
        if payment.is_paid:
            return True
        # Запоздавший webhook не должен отменить более новое состояние.
        current = await SmerchService().get_invoice_status(payment.invoice_id)
        current["_webhook_id"] = payload.get("_webhook_id")
        return await self._apply_smerch_status(
            db, payment, str(current.get("status") or "").upper(), current
        )

    async def _apply_smerch_status(self, db, payment, status, payload) -> bool:
        if (
            str(payload.get("uuid") or "") != payment.invoice_id
            or str(payload.get("external_id") or "") != payment.order_id
            or payload.get("currency") != "RUB"
            or type(payload.get("amount")) is not int
            or payload["amount"] != payment.amount_kopeks
        ):
            logger.error(
                "Smerch: несовпадение uuid/order/суммы/валюты, счёт %s", payment.id
            )
            return False
        if status == SmerchPayment.STATUS_PAID:
            await self._finalize_smerch_payment(db, payment, payload)
        elif not payment.is_paid and status in {
            "PENDING",
            "FAILED",
            "EXPIRED",
            "REFUNDED",
            "CHARGEBACK",
        }:
            # Условный UPDATE не перезапишет PAID при гонке с успешным webhook.
            await db.execute(
                update(SmerchPayment)
                .where(SmerchPayment.id == payment.id, SmerchPayment.is_paid.is_(False))
                .values(
                    status=status,
                    callback_payload=payload,
                    updated_at=datetime.utcnow(),
                )
            )
            await db.commit()
            await db.refresh(payment)
        return True

    # ------------------------------------------------------- статус (кнопка)

    async def get_smerch_payment_status(
        self,
        db: AsyncSession,
        local_payment_id: int,
    ) -> Optional[Dict[str, Any]]:

        payment = await payment_module.get_smerch_payment_by_id(db, local_payment_id)
        if not payment:
            return None

        remote: Optional[Dict[str, Any]] = None
        service = SmerchService()
        if service and not payment.is_paid:
            try:
                remote = await service.get_invoice_status(payment.invoice_id)
            except SmerchAPIError as error:
                logger.error("Ошибка статуса Smerch %s: %s", payment.order_id, error)
            except Exception as error:  # pragma: no cover - safety net
                logger.exception("Непредвиденная ошибка статуса Smerch: %s", error)

        if remote:
            remote_status = str(remote.get("status") or "").upper()
            if remote_status:
                await self._apply_smerch_status(db, payment, remote_status, remote)
                payment = (
                    await payment_module.get_smerch_payment_by_id(db, local_payment_id)
                    or payment
                )

        return {
            "payment": payment,
            "status": payment.status,
            "is_paid": payment.is_paid,
            "remote": remote,
        }

    # -------------------------------------------------------------- зачисление

    async def _finalize_smerch_payment(
        self,
        db: AsyncSession,
        payment: SmerchPayment,
        payload: Dict[str, Any],
    ) -> SmerchPayment:

        # Статус, ledger и баланс фиксируются одной транзакцией. Падение до
        # commit откатит всё; конкурентный webhook дождётся блокировки строки.
        result = await db.execute(
            select(SmerchPayment)
            .where(SmerchPayment.id == payment.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        payment = result.scalar_one()
        if payment.is_paid:
            return payment
        user_result = await db.execute(
            select(User)
            .where(User.id == payment.user_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        user = user_result.scalar_one()
        if user.status == UserStatus.ERASED.value:
            # Счёт создан до стирания: деньги не зачисляем, счёт закрываем как терминальный.
            logger.warning(
                "Smerch: счёт %s оплачен после стирания пользователя %s, зачисление пропущено",
                payment.id,
                user.id,
            )
            payment.status = "FAILED"
            payment.callback_payload = payload
            payment.updated_at = datetime.utcnow()
            await db.commit()
            return payment
        credit_amount_kopeks = int(payment.amount_kopeks)
        old_balance = user.balance_kopeks
        was_first_topup = not user.has_made_first_topup
        transaction = Transaction(
            user_id=user.id,
            type=TransactionType.DEPOSIT.value,
            amount_kopeks=credit_amount_kopeks,
            description=f"Пополнение через Smerch ({payment.order_id})",
            payment_method=PaymentMethod.SMERCH.value,
            external_id=payment.invoice_id,
            is_completed=True,
            completed_at=datetime.utcnow(),
        )
        db.add(transaction)
        await db.flush()
        payment.transaction_id = transaction.id
        payment.is_paid = True
        payment.status = SmerchPayment.STATUS_PAID
        payment.paid_at = datetime.utcnow()
        payment.callback_payload = payload
        user.balance_kopeks += credit_amount_kopeks
        user.has_made_first_topup = True
        user.updated_at = datetime.utcnow()
        await db.commit()
        await db.refresh(user)

        from app.services.payment_service import get_user_by_id

        user = await get_user_by_id(db, user.id)
        if user is None:
            return payment
        user_bot, brand_bot_id = self._smerch_payment_bot(payment, user)

        existing_metadata = dict(getattr(payment, "metadata_json", {}) or {})
        invoice_message = existing_metadata.get("invoice_message") or {}
        if user_bot and invoice_message:
            chat_id = invoice_message.get("chat_id")
            message_id = invoice_message.get("message_id")
            if chat_id and message_id:
                try:
                    await user_bot.delete_message(chat_id, message_id)
                except (
                    Exception
                ) as delete_error:  # pragma: no cover - depends on rights
                    logger.warning(
                        "Не удалось удалить счёт Smerch %s: %s",
                        message_id,
                        delete_error,
                    )
                else:
                    existing_metadata.pop("invoice_message", None)
        existing_metadata["callback"] = payload

        await payment_module.update_smerch_payment(
            db,
            payment,
            callback_payload=payload,
            metadata=existing_metadata,
        )

        await _record_router_payment(
            db,
            gateway=GATEWAY,
            payment=payment,
            transaction=transaction,
            amount_kopeks=credit_amount_kopeks,
        )

        try:
            from app.services.referral_service import process_referral_topup

            await process_referral_topup(
                db, user.id, credit_amount_kopeks, getattr(self, "bot", None)
            )
        except Exception as error:
            logger.error("Ошибка обработки реферального пополнения Smerch: %s", error)

        if getattr(self, "bot", None):
            try:
                from app.services.admin_notification_service import (
                    AdminNotificationService,
                )

                notification_service = AdminNotificationService(self.bot)
                await notification_service.send_balance_topup_notification(
                    user,
                    transaction,
                    old_balance,
                    topup_status=(
                        "🆕 Первое пополнение" if was_first_topup else "🔄 Пополнение"
                    ),
                    referrer_info=format_referrer_info(user),
                    subscription=getattr(user, "subscription", None),
                    promo_group=user.get_primary_promo_group(),
                    db=db,
                )
            except Exception as error:
                logger.error("Ошибка отправки админ уведомления Smerch: %s", error)

        auto_purchase_success = False
        try:
            from app.services.user_cart_service import user_cart_service

            checkout_snapshot = extract_checkout_snapshot(payment)
            has_saved_cart = await user_cart_service.has_user_cart(user.id)
            if has_saved_cart or checkout_snapshot:
                try:
                    auto_purchase_success = await auto_purchase_saved_cart_after_topup(
                        db,
                        user,
                        bot=user_bot,
                        checkout_snapshot=checkout_snapshot,
                    )
                except Exception as auto_error:
                    logger.error(
                        "Ошибка автоматической покупки подписки для пользователя %s: %s",
                        user.id,
                        auto_error,
                        exc_info=True,
                    )
        except Exception as error:
            logger.debug("Не удалось проверить корзину после Smerch: %s", error)

        if not auto_purchase_success:
            await self._notify_smerch_topup(
                user, credit_amount_kopeks, user_bot, brand_bot_id
            )

        return payment

    async def _notify_smerch_topup(
        self, user: Any, amount_kopeks: int, bot: Any, brand_bot_id: Optional[int]
    ) -> None:
        if not bot or not getattr(user, "telegram_id", None):
            return
        with brand_scope(brand_bot_id):
            try:
                keyboard = await self.build_topup_success_keyboard(user)
                await bot.send_message(
                    user.telegram_id,
                    format_topup_success_message(settings.format_price(amount_kopeks)),
                    parse_mode="HTML",
                    reply_markup=keyboard,
                )
            except Exception as error:
                logger.error(
                    "Ошибка отправки уведомления пользователю Smerch: %s", error
                )
