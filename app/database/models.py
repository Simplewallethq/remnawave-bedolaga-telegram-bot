from datetime import datetime, timedelta, time, date
from typing import Optional, List, Dict, Any
from enum import Enum

from sqlalchemy import (
    Column,
    Integer,
    String,
    DateTime,
    Date,
    Time,
    Boolean,
    Text,
    ForeignKey,
    Float,
    JSON,
    BigInteger,
    UniqueConstraint,
    Index,
    Table,
    SmallInteger,
    Numeric,
)
from sqlalchemy.ext.declarative import declarative_base
from sqlalchemy.orm import relationship, Mapped, mapped_column
from sqlalchemy.sql import func, text


Base = declarative_base()


server_squad_promo_groups = Table(
    "server_squad_promo_groups",
    Base.metadata,
    Column(
        "server_squad_id",
        Integer,
        ForeignKey("server_squads.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column(
        "promo_group_id",
        Integer,
        ForeignKey("promo_groups.id", ondelete="CASCADE"),
        primary_key=True,
    ),
)


class UserStatus(Enum):
    ACTIVE = "active"
    BLOCKED = "blocked"
    DELETED = "deleted"
    # Стёрт по запросу пользователя: строка обезличена и остаётся якорем платежей.
    ERASED = "erased"


class SubscriptionStatus(Enum):
    TRIAL = "trial"
    ACTIVE = "active"
    EXPIRED = "expired"
    DISABLED = "disabled"
    PENDING = "pending"


class TransactionType(Enum):
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    SUBSCRIPTION_PAYMENT = "subscription_payment"
    REFUND = "refund"
    REFERRAL_REWARD = "referral_reward"
    POLL_REWARD = "poll_reward"


class RayTransactionType(Enum):
    REFERRAL_PURCHASE = "referral_purchase"  # начисление за квалифицирующую покупку реферала
    SPEND = "spend"                          # списание (призы)
    REFUND = "refund"                        # возврат лучей за отменённую заявку на приз
    ADJUSTMENT = "adjustment"                # ручная корректировка админом


class RayPrizeClaimStatus(Enum):
    PENDING = "pending"      # 🟡 В обработке — лучи зарезервированы (списаны, возврат при отмене)
    COMPLETED = "completed"  # 🟢 Выполнено
    CANCELLED = "cancelled"  # ⚪ Отменено — лучи возвращены


class WithdrawalStatus(Enum):
    PENDING = "pending"    # 🟡 Ожидает — сумма зарезервирована (списана с баланса)
    PAID = "paid"          # 🟢 Выплачено админом
    REJECTED = "rejected"  # 🔴 Отклонено — сумма возвращена на баланс


class PromoCodeType(Enum):
    BALANCE = "balance"
    SUBSCRIPTION_DAYS = "subscription_days"
    TRIAL_SUBSCRIPTION = "trial_subscription"
    PROMO_GROUP = "promo_group"


class PaymentMethod(Enum):
    TELEGRAM_STARS = "telegram_stars"
    TRIBUTE = "tribute"
    YOOKASSA = "yookassa"
    CRYPTOBOT = "cryptobot"
    HELEKET = "heleket"
    MULENPAY = "mulenpay"
    PAL24 = "pal24"
    WATA = "wata"
    PLATEGA = "platega"
    CLOUDPAYMENTS = "cloudpayments"
    ONEPAYMENT = "onepayment"
    AURAPAY = "aurapay"
    SMERCH = "smerch"
    MANUAL = "manual"
    APPLE_IAP = "apple_iap"


class MainMenuButtonActionType(Enum):
    URL = "url"
    MINI_APP = "mini_app"


class MainMenuButtonVisibility(Enum):
    ALL = "all"
    ADMINS = "admins"
    SUBSCRIBERS = "subscribers"

class YooKassaPayment(Base):
    __tablename__ = "yookassa_payments"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    yookassa_payment_id = Column(String(255), unique=True, nullable=False, index=True)
    amount_kopeks = Column(Integer, nullable=False)
    currency = Column(String(3), default="RUB", nullable=False)
    description = Column(Text, nullable=True)
    status = Column(String(50), nullable=False)  
    is_paid = Column(Boolean, default=False)
    is_captured = Column(Boolean, default=False)
    confirmation_url = Column(Text, nullable=True)
    metadata_json = Column(JSON, nullable=True)
    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)
    payment_method_type = Column(String(50), nullable=True) 
    refundable = Column(Boolean, default=False)
    test_mode = Column(Boolean, default=False)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    yookassa_created_at = Column(DateTime, nullable=True) 
    captured_at = Column(DateTime, nullable=True) 
    user = relationship("User", backref="yookassa_payments")
    transaction = relationship("Transaction", backref="yookassa_payment")
    
    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100
    
    @property
    def is_pending(self) -> bool:
        return self.status == "pending"

    @property
    def is_succeeded(self) -> bool:
        return self.status == "succeeded" and self.is_paid

    @property
    def is_failed(self) -> bool:
        return self.status in ["canceled", "failed"]

    @property
    def can_be_captured(self) -> bool:
        return self.status == "waiting_for_capture"

    def __repr__(self):
        return f"<YooKassaPayment(id={self.id}, yookassa_id={self.yookassa_payment_id}, amount={self.amount_rubles}₽, status={self.status})>"


class AppleIapTransaction(Base):
    __tablename__ = "apple_iap_transactions"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    transaction_id = Column(String(255), unique=True, nullable=False, index=True)
    original_transaction_id = Column(String(255), nullable=False, index=True)
    product_id = Column(String(255), nullable=False)
    environment = Column(String(20), nullable=False)
    expires_date = Column(DateTime, nullable=False)
    purchase_date = Column(DateTime, nullable=False)
    transaction_record_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)
    created_at = Column(DateTime, default=func.now())

    user = relationship("User", backref="apple_iap_transactions")
    transaction = relationship("Transaction", backref="apple_iap_transaction")


class CryptoBotPayment(Base):
    __tablename__ = "cryptobot_payments"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    
    invoice_id = Column(String(255), unique=True, nullable=False, index=True)
    amount = Column(String(50), nullable=False)
    asset = Column(String(10), nullable=False)
    
    status = Column(String(50), nullable=False)
    description = Column(Text, nullable=True)
    payload = Column(Text, nullable=True)
    metadata_json = Column(JSON, nullable=True)

    bot_invoice_url = Column(Text, nullable=True)
    mini_app_invoice_url = Column(Text, nullable=True)
    web_app_invoice_url = Column(Text, nullable=True)
    
    paid_at = Column(DateTime, nullable=True)
    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)
    
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    user = relationship("User", backref="cryptobot_payments")
    transaction = relationship("Transaction", backref="cryptobot_payment")
    
    @property
    def amount_float(self) -> float:
        try:
            return float(self.amount)
        except (ValueError, TypeError):
            return 0.0
    
    @property
    def is_paid(self) -> bool:
        return self.status == "paid"
    
    @property
    def is_pending(self) -> bool:
        return self.status == "active"
    
    @property
    def is_expired(self) -> bool:
        return self.status == "expired"
    
    def __repr__(self):
        return f"<CryptoBotPayment(id={self.id}, invoice_id={self.invoice_id}, amount={self.amount} {self.asset}, status={self.status})>"


class HeleketPayment(Base):
    __tablename__ = "heleket_payments"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    uuid = Column(String(255), unique=True, nullable=False, index=True)
    order_id = Column(String(128), unique=True, nullable=False, index=True)

    amount = Column(String(50), nullable=False)
    currency = Column(String(10), nullable=False)
    payer_amount = Column(String(50), nullable=True)
    payer_currency = Column(String(10), nullable=True)
    exchange_rate = Column(Float, nullable=True)
    discount_percent = Column(Integer, nullable=True)

    status = Column(String(50), nullable=False)
    payment_url = Column(Text, nullable=True)
    metadata_json = Column(JSON, nullable=True)

    paid_at = Column(DateTime, nullable=True)
    expires_at = Column(DateTime, nullable=True)
    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="heleket_payments")
    transaction = relationship("Transaction", backref="heleket_payment")

    @property
    def amount_float(self) -> float:
        try:
            return float(self.amount)
        except (TypeError, ValueError):
            return 0.0

    @property
    def amount_kopeks(self) -> int:
        return int(round(self.amount_float * 100))

    @property
    def payer_amount_float(self) -> float:
        try:
            return float(self.payer_amount) if self.payer_amount is not None else 0.0
        except (TypeError, ValueError):
            return 0.0

    @property
    def is_paid(self) -> bool:
        return self.status in {"paid", "paid_over"}

    def __repr__(self):
        return (
            "<HeleketPayment(id={id}, uuid={uuid}, order_id={order_id}, amount={amount}"
            " {currency}, status={status})>"
        ).format(
            id=self.id,
            uuid=self.uuid,
            order_id=self.order_id,
            amount=self.amount,
            currency=self.currency,
            status=self.status,
        )


class MulenPayPayment(Base):
    __tablename__ = "mulenpay_payments"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    mulen_payment_id = Column(Integer, nullable=True, index=True)
    uuid = Column(String(255), unique=True, nullable=False, index=True)
    amount_kopeks = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="RUB")
    description = Column(Text, nullable=True)

    status = Column(String(50), nullable=False, default="created")
    is_paid = Column(Boolean, default=False)
    paid_at = Column(DateTime, nullable=True)

    payment_url = Column(Text, nullable=True)
    metadata_json = Column(JSON, nullable=True)
    callback_payload = Column(JSON, nullable=True)

    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="mulenpay_payments")
    transaction = relationship("Transaction", backref="mulenpay_payment")

    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            "<MulenPayPayment(id={0}, mulen_id={1}, amount={2}₽, status={3})>".format(
                self.id,
                self.mulen_payment_id,
                self.amount_rubles,
                self.status,
            )
        )


class Pal24Payment(Base):
    __tablename__ = "pal24_payments"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    bill_id = Column(String(255), unique=True, nullable=False, index=True)
    order_id = Column(String(255), nullable=True, index=True)
    amount_kopeks = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="RUB")
    description = Column(Text, nullable=True)
    type = Column(String(20), nullable=False, default="normal")

    status = Column(String(50), nullable=False, default="NEW")
    is_active = Column(Boolean, default=True)
    is_paid = Column(Boolean, default=False)
    paid_at = Column(DateTime, nullable=True)
    last_status = Column(String(50), nullable=True)
    last_status_checked_at = Column(DateTime, nullable=True)

    link_url = Column(Text, nullable=True)
    link_page_url = Column(Text, nullable=True)
    metadata_json = Column(JSON, nullable=True)
    callback_payload = Column(JSON, nullable=True)

    payment_id = Column(String(255), nullable=True, index=True)
    payment_status = Column(String(50), nullable=True)
    payment_method = Column(String(50), nullable=True)
    balance_amount = Column(String(50), nullable=True)
    balance_currency = Column(String(10), nullable=True)
    payer_account = Column(String(255), nullable=True)

    ttl = Column(Integer, nullable=True)
    expires_at = Column(DateTime, nullable=True)

    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="pal24_payments")
    transaction = relationship("Transaction", backref="pal24_payment")

    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100

    @property
    def is_pending(self) -> bool:
        return self.status in {"NEW", "PROCESS"}

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            "<Pal24Payment(id={0}, bill_id={1}, amount={2}₽, status={3})>".format(
                self.id,
                self.bill_id,
                self.amount_rubles,
                self.status,
            )
        )


class WataPayment(Base):
    __tablename__ = "wata_payments"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    payment_link_id = Column(String(64), unique=True, nullable=False, index=True)
    order_id = Column(String(255), nullable=True, index=True)
    amount_kopeks = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="RUB")
    description = Column(Text, nullable=True)
    type = Column(String(50), nullable=True)

    status = Column(String(50), nullable=False, default="Opened")
    is_paid = Column(Boolean, default=False)
    paid_at = Column(DateTime, nullable=True)
    last_status = Column(String(50), nullable=True)
    terminal_public_id = Column(String(64), nullable=True)

    url = Column(Text, nullable=True)
    success_redirect_url = Column(Text, nullable=True)
    fail_redirect_url = Column(Text, nullable=True)
    metadata_json = Column(JSON, nullable=True)
    callback_payload = Column(JSON, nullable=True)

    expires_at = Column(DateTime, nullable=True)

    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="wata_payments")
    transaction = relationship("Transaction", backref="wata_payment")

    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            "<WataPayment(id={0}, link_id={1}, amount={2}₽, status={3})>".format(
                self.id,
                self.payment_link_id,
                self.amount_rubles,
                self.status,
            )
        )


class PlategaSubscription(Base):
    __tablename__ = "platega_subscriptions"
    __table_args__ = (
        Index("ix_platega_subscriptions_user_status", "user_id", "status"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    # A nullable unique slot prevents concurrent active subscriptions per user.
    active_user_id = Column(Integer, unique=True, nullable=True, index=True)

    platega_subscription_id = Column(String(255), unique=True, nullable=False, index=True)
    amount_kopeks = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="RUB")
    description = Column(Text, nullable=True)
    status = Column(String(50), nullable=False, default="PENDING")

    redirect_url = Column(Text, nullable=True)
    next_charge_at = Column(DateTime, nullable=True)
    last_callback_payload = Column(JSON, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)

    # Автоплатеж на продлении тарифа (renewal_autopay_service). NULL — старое
    # автопополнение баланса на сумму, которую человек ввёл сам.
    purpose = Column(String(32), nullable=True)
    plan_id = Column(Integer, nullable=True)
    period_days = Column(Integer, nullable=True)
    # Цена тарифа со скидкой автоплатежа и цена выделенного IP: в сумме = amount_kopeks.
    tariff_price_kopeks = Column(Integer, nullable=True)
    dedicated_ip_kopeks = Column(Integer, nullable=True)
    # Разовая цена тарифа на момент подключения (для учёта скидки).
    base_price_kopeks = Column(Integer, nullable=True)
    # next_charge_at, для которого уже ушло напоминание за 3 дня / за день.
    reminder_far_for = Column(DateTime, nullable=True)
    reminder_near_for = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="platega_subscriptions")

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            "<PlategaSubscription(id={0}, subscription_id={1}, user_id={2}, status={3})>".format(
                self.id,
                self.platega_subscription_id,
                self.user_id,
                self.status,
            )
        )


class PlategaPayment(Base):
    __tablename__ = "platega_payments"
    __table_args__ = (
        Index("ix_platega_payments_unpaid_created", "is_paid", "created_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    platega_transaction_id = Column(String(255), unique=True, nullable=True, index=True)
    correlation_id = Column(String(64), unique=True, nullable=False, index=True)
    amount_kopeks = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="RUB")
    description = Column(Text, nullable=True)

    payment_method_code = Column(Integer, nullable=False)
    status = Column(String(50), nullable=False, default="PENDING")
    is_paid = Column(Boolean, default=False)
    paid_at = Column(DateTime, nullable=True)

    redirect_url = Column(Text, nullable=True)
    return_url = Column(Text, nullable=True)
    failed_url = Column(Text, nullable=True)
    payload = Column(String(255), nullable=True)
    metadata_json = Column(JSON, nullable=True)
    callback_payload = Column(JSON, nullable=True)

    expires_at = Column(DateTime, nullable=True)

    subscription_id = Column(
        Integer,
        ForeignKey("platega_subscriptions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="platega_payments")
    subscription = relationship("PlategaSubscription", backref="payments")
    transaction = relationship("Transaction", backref="platega_payment")

    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            "<PlategaPayment(id={0}, transaction_id={1}, amount={2}₽, status={3}, method={4})>".format(
                self.id,
                self.platega_transaction_id,
                self.amount_rubles,
                self.status,
                self.payment_method_code,
            )
        )


class OnePaymentBinding(Base):
    """Привязка счёта СБП к пользователю (токен рекуррентов 1Payment).

    Токен приходит в колбеке после успешного платежа с subscribe=1. Одна
    активная привязка на пользователя — nullable-unique слот active_user_id,
    как у PlategaSubscription.
    """

    __tablename__ = "onepayment_bindings"
    __table_args__ = (
        Index("ix_onepayment_bindings_user_status", "user_id", "status"),
    )

    STATUS_ACTIVE = "ACTIVE"
    STATUS_CANCELLED = "CANCELLED"
    STATUS_FAILED = "FAILED"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    active_user_id = Column(Integer, unique=True, nullable=True, index=True)

    token = Column(String(255), nullable=False)
    status = Column(String(20), nullable=False, default="ACTIVE")

    source_payment_id = Column(
        Integer,
        ForeignKey("onepayment_payments.id", ondelete="SET NULL", use_alter=True),
        nullable=True,
    )

    last_charge_at = Column(DateTime, nullable=True)
    last_charge_status = Column(String(20), nullable=True)
    # end_date подписки (без микросекунд), за которую продление уже проведено
    last_charged_period_end = Column(DateTime, nullable=True)
    failed_attempts = Column(Integer, nullable=False, default=0, server_default="0")
    cancelled_at = Column(DateTime, nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="onepayment_bindings")

    @property
    def is_active(self) -> bool:
        return self.status == self.STATUS_ACTIVE and self.active_user_id is not None

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return "<OnePaymentBinding(id={0}, user_id={1}, status={2})>".format(
            self.id, self.user_id, self.status
        )


class OnePaymentPayment(Base):
    __tablename__ = "onepayment_payments"
    __table_args__ = (
        Index("ix_onepayment_payments_unpaid_created", "is_paid", "created_at"),
    )

    STATUS_INIT = "INIT"
    STATUS_PENDING = "PENDING"
    STATUS_SUCCESS = "SUCCESS"
    STATUS_FAILURE = "FAILURE"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    # Наш идентификатор заказа (user_data в терминах 1Payment) — уникален в рамках партнёра
    user_data = Column(String(255), unique=True, nullable=False, index=True)
    # order_id на стороне 1Payment
    provider_order_id = Column(String(255), unique=True, nullable=True, index=True)

    amount_kopeks = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="RUB")
    description = Column(Text, nullable=True)

    status = Column(String(20), nullable=False, default="INIT")
    status_code = Column(String(50), nullable=True)
    is_paid = Column(Boolean, default=False, nullable=False, server_default="false")
    paid_at = Column(DateTime, nullable=True)

    url = Column(Text, nullable=True)
    is_recurring = Column(Boolean, default=False, nullable=False, server_default="false")
    binding_id = Column(
        Integer,
        ForeignKey("onepayment_bindings.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )

    metadata_json = Column(JSON, nullable=True)
    callback_payload = Column(JSON, nullable=True)
    expires_at = Column(DateTime, nullable=True)

    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="onepayment_payments")
    binding = relationship(
        "OnePaymentBinding", backref="payments", foreign_keys=[binding_id]
    )
    transaction = relationship("Transaction", backref="onepayment_payment")

    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            "<OnePaymentPayment(id={0}, user_data={1}, amount={2}₽, status={3}, recurring={4})>".format(
                self.id, self.user_data, self.amount_rubles, self.status, self.is_recurring
            )
        )


class AurapayPayment(Base):
    __tablename__ = "aurapay_payments"
    __table_args__ = (
        Index("ix_aurapay_payments_unpaid_created", "is_paid", "created_at"),
    )

    STATUS_PENDING = "PENDING"
    STATUS_PAID = "PAID"
    STATUS_EXPIRED = "EXPIRED"
    STATUS_REFUNDED = "REFUNDED"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    # Наш order_id (уникален в рамках кассы) и id инвойса на стороне AuraPay
    order_id = Column(String(255), unique=True, nullable=False, index=True)
    invoice_id = Column(String(64), unique=True, nullable=True, index=True)

    amount_kopeks = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="RUB")
    description = Column(Text, nullable=True)

    status = Column(String(20), nullable=False, default="PENDING")
    is_paid = Column(Boolean, default=False, nullable=False, server_default="false")
    paid_at = Column(DateTime, nullable=True)

    url = Column(Text, nullable=True)
    metadata_json = Column(JSON, nullable=True)
    callback_payload = Column(JSON, nullable=True)
    expires_at = Column(DateTime, nullable=True)

    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="aurapay_payments")
    transaction = relationship("Transaction", backref="aurapay_payment")

    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return "<AurapayPayment(id={0}, order_id={1}, amount={2}₽, status={3})>".format(
            self.id, self.order_id, self.amount_rubles, self.status
        )


class SmerchPayment(Base):
    __tablename__ = "smerch_payments"
    __table_args__ = (
        Index("ix_smerch_payments_unpaid_created", "is_paid", "created_at"),
    )

    STATUS_PENDING = "PENDING"
    STATUS_PAID = "PAID"
    STATUS_EXPIRED = "EXPIRED"
    STATUS_REFUNDED = "REFUNDED"
    STATUS_FAILED = "FAILED"
    STATUS_CHARGEBACK = "CHARGEBACK"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    # Наш order_id (уникален в рамках кассы) и id инвойса на стороне Smerch
    order_id = Column(String(255), unique=True, nullable=False, index=True)
    invoice_id = Column(String(64), unique=True, nullable=True, index=True)

    amount_kopeks = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="RUB")
    description = Column(Text, nullable=True)

    status = Column(String(20), nullable=False, default="PENDING")
    is_paid = Column(Boolean, default=False, nullable=False, server_default="false")
    paid_at = Column(DateTime, nullable=True)

    url = Column(Text, nullable=True)
    metadata_json = Column(JSON, nullable=True)
    callback_payload = Column(JSON, nullable=True)
    expires_at = Column(DateTime, nullable=True)

    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="smerch_payments")
    transaction = relationship("Transaction", backref="smerch_payment")

    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return "<SmerchPayment(id={0}, order_id={1}, amount={2}₽, status={3})>".format(
            self.id, self.order_id, self.amount_rubles, self.status
        )


class CloudPaymentsPayment(Base):
    __tablename__ = "cloudpayments_payments"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)

    # CloudPayments идентификаторы
    transaction_id_cp = Column(Integer, unique=True, nullable=True, index=True)  # TransactionId от CloudPayments
    invoice_id = Column(String(255), unique=True, nullable=False, index=True)  # Наш InvoiceId

    amount_kopeks = Column(Integer, nullable=False)
    currency = Column(String(10), nullable=False, default="RUB")
    description = Column(Text, nullable=True)

    status = Column(String(50), nullable=False, default="pending")  # pending, completed, failed, authorized
    is_paid = Column(Boolean, default=False)
    paid_at = Column(DateTime, nullable=True)

    # Данные карты (маскированные)
    card_first_six = Column(String(6), nullable=True)
    card_last_four = Column(String(4), nullable=True)
    card_type = Column(String(50), nullable=True)  # Visa, MasterCard, etc.
    card_exp_date = Column(String(10), nullable=True)  # MM/YY

    # Токен для рекуррентных платежей
    token = Column(String(255), nullable=True)

    # URL для оплаты (виджет)
    payment_url = Column(Text, nullable=True)

    # Email плательщика
    email = Column(String(255), nullable=True)

    # Тестовый режим
    test_mode = Column(Boolean, default=False)

    # Дополнительные данные
    metadata_json = Column(JSON, nullable=True)
    callback_payload = Column(JSON, nullable=True)

    # Связь с транзакцией в нашей системе
    transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", backref="cloudpayments_payments")
    transaction = relationship("Transaction", backref="cloudpayments_payment")

    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100

    @property
    def is_pending(self) -> bool:
        return self.status == "pending"

    @property
    def is_completed(self) -> bool:
        return self.status == "completed" and self.is_paid

    @property
    def is_failed(self) -> bool:
        return self.status == "failed"

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            "<CloudPaymentsPayment(id={0}, invoice={1}, amount={2}₽, status={3})>".format(
                self.id,
                self.invoice_id,
                self.amount_rubles,
                self.status,
            )
        )


class PromoGroup(Base):
    __tablename__ = "promo_groups"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), unique=True, nullable=False)
    priority = Column(Integer, nullable=False, default=0, index=True)
    server_discount_percent = Column(Integer, nullable=False, default=0)
    traffic_discount_percent = Column(Integer, nullable=False, default=0)
    device_discount_percent = Column(Integer, nullable=False, default=0)
    period_discounts = Column(JSON, nullable=True, default=dict)
    auto_assign_total_spent_kopeks = Column(Integer, nullable=True, default=None)
    apply_discounts_to_addons = Column(Boolean, nullable=False, default=True)
    is_default = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    users = relationship("User", back_populates="promo_group")
    user_promo_groups = relationship("UserPromoGroup", back_populates="promo_group", cascade="all, delete-orphan")
    server_squads = relationship(
        "ServerSquad",
        secondary=server_squad_promo_groups,
        back_populates="allowed_promo_groups",
        lazy="selectin",
    )

    def _get_period_discounts_map(self) -> Dict[int, int]:
        raw_discounts = self.period_discounts or {}

        if isinstance(raw_discounts, dict):
            items = raw_discounts.items()
        else:
            items = []

        normalized: Dict[int, int] = {}

        for key, value in items:
            try:
                period = int(key)
                percent = int(value)
            except (TypeError, ValueError):
                continue

            normalized[period] = max(0, min(100, percent))

        return normalized

    def _get_period_discount(self, period_days: Optional[int]) -> int:
        if not period_days:
            return 0

        discounts = self._get_period_discounts_map()

        if period_days in discounts:
            return discounts[period_days]

        if self.is_default:
            try:
                from app.config import settings

                if settings.is_base_promo_group_period_discount_enabled():
                    config_discounts = settings.get_base_promo_group_period_discounts()
                    return config_discounts.get(period_days, 0)
            except Exception:
                return 0

        return 0

    def get_discount_percent(self, category: str, period_days: Optional[int] = None) -> int:
        if category == "period":
            return max(0, min(100, self._get_period_discount(period_days)))

        mapping = {
            "servers": self.server_discount_percent,
            "traffic": self.traffic_discount_percent,
            "devices": self.device_discount_percent,
        }
        percent = mapping.get(category) or 0

        if percent == 0 and self.is_default:
            base_period_discount = self._get_period_discount(period_days)
            percent = max(percent, base_period_discount)

        return max(0, min(100, percent))


class UserPromoGroup(Base):
    """Таблица связи Many-to-Many между пользователями и промогруппами."""
    __tablename__ = "user_promo_groups"

    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    promo_group_id = Column(Integer, ForeignKey("promo_groups.id", ondelete="CASCADE"), primary_key=True)
    assigned_at = Column(DateTime, default=func.now())
    assigned_by = Column(String(50), default="system")

    user = relationship("User", back_populates="user_promo_groups")
    promo_group = relationship("PromoGroup", back_populates="user_promo_groups")

    def __repr__(self):
        return f"<UserPromoGroup(user_id={self.user_id}, promo_group_id={self.promo_group_id}, assigned_by='{self.assigned_by}')>"


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        Index(
            "uq_users_tg_legacy",
            "telegram_id",
            unique=True,
            postgresql_where=text("account_scope_bot_id IS NULL"),
            sqlite_where=text("account_scope_bot_id IS NULL"),
        ),
        Index(
            "uq_users_tg_scope",
            "telegram_id",
            "account_scope_bot_id",
            unique=True,
            postgresql_where=text("account_scope_bot_id IS NOT NULL"),
            sqlite_where=text("account_scope_bot_id IS NOT NULL"),
        ),
    )

    id = Column(Integer, primary_key=True, index=True)
    # telegram_id может быть NULL для пользователей, зарегистрированных через веб-кабинет.
    # Не уникален: у нового пользователя свой аккаунт на каждый скоуп бота
    # (account_scope_bot_id), см. индексы в __table_args__.
    telegram_id = Column(BigInteger, index=True, nullable=True)
    username = Column(String(255), nullable=True)
    first_name = Column(String(255), nullable=True)
    last_name = Column(String(255), nullable=True)
    # Веб-аутентификация (личный кабинет без Telegram)
    email = Column(String(255), unique=True, index=True, nullable=True)
    password_hash = Column(String(255), nullable=True)
    email_verified = Column(Boolean, default=False, nullable=False)
    # Пароль задал сам пользователь (резервный вход «почта + пароль», если
    # внешний вход недоступен). NULL — пароля нет или в password_hash заглушка.
    password_set_at = Column(DateTime, nullable=True)
    # Зашифрованная копия пароля для поддержки: сверка «примерно похожего»
    # пароля при восстановлении. Наружу отдаётся только процент сходства.
    password_escrow = Column(Text, nullable=True)
    auth_source = Column(String(20), default="telegram", nullable=False)
    status = Column(String(20), default=UserStatus.ACTIVE.value)
    language = Column(String(5), default="ru")
    language_code = Column(String(10), nullable=True)  # язык интерфейса Telegram-клиента (from_user.language_code), трекинг
    balance_kopeks = Column(Integer, default=0)
    used_promocodes = Column(Integer, default=0) 
    has_had_paid_subscription = Column(Boolean, default=False, nullable=False)
    referred_by_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    referral_code = Column(String(20), unique=True, nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    last_activity = Column(DateTime, default=func.now())
    remnawave_uuid = Column(String(255), nullable=True, unique=True)
    broadcasts = relationship("BroadcastHistory", back_populates="admin")
    referrals = relationship("User", backref="referrer", remote_side=[id], foreign_keys="User.referred_by_id")
    subscription = relationship("Subscription", back_populates="user", uselist=False)
    transactions = relationship("Transaction", back_populates="user")
    referral_earnings = relationship("ReferralEarning", foreign_keys="ReferralEarning.user_id", back_populates="user")
    discount_offers = relationship("DiscountOffer", back_populates="user")
    promo_offer_logs = relationship("PromoOfferLog", back_populates="user")
    feedbacks = relationship("Feedback", back_populates="user")
    lifetime_used_traffic_bytes = Column(BigInteger, default=0)
    auto_promo_group_assigned = Column(Boolean, nullable=False, default=False)
    auto_promo_group_threshold_kopeks = Column(BigInteger, nullable=False, default=0)
    referral_commission_percent = Column(Integer, nullable=True)
    # Партнёрский аккаунт: повышенная реферальная комиссия и никаких лучей.
    # Не путать с Subscription.is_partner — там речь про саму подписку.
    is_partner = Column(Boolean, nullable=False, default=False, server_default="false")
    # Суммарные пополнения реферала (для квалификации в партнёрской программе)
    referral_total_topup_kopeks = Column(BigInteger, nullable=False, default=0)
    # Счётчик рефералов партнёра, внёсших суммарно более 1000₽
    qualified_referrals_count = Column(Integer, nullable=False, default=0)
    # Лучи (реферальные баллы). Кошелёк rays_balance можно тратить (в будущем),
    # rays_lifetime_earned — неубывающий счётчик под статусы/ачивки/рейтинг.
    rays_balance = Column(Integer, nullable=False, default=0, server_default="0")
    rays_lifetime_earned = Column(Integer, nullable=False, default=0, server_default="0")
    # Флаг на реферале: начислены ли уже лучи рефереру за этого пользователя.
    # Смысловой только при referred_by_id IS NOT NULL.
    rays_credited = Column(Boolean, nullable=False, default=False, server_default="false")
    promo_offer_discount_percent = Column(Integer, nullable=False, default=0)
    promo_offer_discount_source = Column(String(100), nullable=True)
    promo_offer_discount_expires_at = Column(DateTime, nullable=True)
    tariff_pricing_cohort_override = Column(String(8), nullable=True)
    # A/B «доступ за 1 ₽ вместо триала»: control / paid_trial, NULL — вне теста.
    trial_offer_variant = Column(String(16), nullable=True, index=True)
    # Когда неоплатившему гейт выдали обычный бесплатный триал (фоллбэк A/B).
    paid_trial_fallback_at = Column(DateTime, nullable=True)
    # A/B «год вместо месяца»: control / year_screen, NULL — вне теста.
    year_upsell_variant = Column(String(16), nullable=True, index=True)
    # A/B «автоплатеж на продлении»: autopay / control, NULL — не попадал.
    renewal_autopay_variant = Column(String(16), nullable=True, index=True)
    last_remnawave_sync = Column(DateTime, nullable=True)
    trojan_password = Column(String(255), nullable=True)
    vless_uuid = Column(String(255), nullable=True)
    ss_password = Column(String(255), nullable=True)
    has_made_first_topup: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    has_connected_to_vpn: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    has_used_mobile_app: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    promo_group_id = Column(Integer, ForeignKey("promo_groups.id", ondelete="RESTRICT"), nullable=True, index=True)
    promo_group = relationship("PromoGroup", back_populates="users")
    user_promo_groups = relationship("UserPromoGroup", back_populates="user", cascade="all, delete-orphan")
    poll_responses = relationship("PollResponse", back_populates="user")
    last_pinned_message_id = Column(Integer, nullable=True)
    bot_id = Column(BigInteger, nullable=True)
    # Скоуп аккаунта: NULL — старый общий аккаунт (один на все боты, заведён до
    # разделения); иначе Telegram id копикета или основного бота (скоуп Leto:
    # основной + его копии). Пара (telegram_id, скоуп) уникальна.
    account_scope_bot_id = Column(BigInteger, nullable=True)
    raw_start_payload = Column(String(64), nullable=True)
    attribution_source = Column(String(100), nullable=True)
    attribution_campaign_id = Column(String(8), nullable=True, index=True)
    # Атрибуция установки мобильного приложения (Google Play Install Referrer).
    # tg_user_id — Telegram ID из referrer-строки; НЕ telegram_id (тот unique,
    # и этим же Telegram ID может владеть отдельный нативный TG-аккаунт).
    acquisition_source = Column(String(100), nullable=True)
    # Метки рекламы при регистрации в веб-кабинете: from, utm_*, yclid, referrer
    # (см. app/utils/signup_attribution.py). Пишется один раз, при создании аккаунта.
    signup_attribution = Column(JSON, nullable=True)
    tg_user_id = Column(BigInteger, nullable=True)
    # Клиент мобильного приложения из заголовка x-appName ('letoAndroid/1.2.1');
    # last-touch: обновляется при каждом обращении приложения к API.
    last_app_name = Column(String(100), nullable=True)

    @property
    def balance_rubles(self) -> float:
        return self.balance_kopeks / 100

    @property
    def full_name(self) -> str:
        parts = [self.first_name, self.last_name]
        joined = " ".join(filter(None, parts))
        if joined:
            return joined
        if self.username:
            return self.username
        if self.telegram_id:
            return f"ID{self.telegram_id}"
        if self.email:
            return self.email
        return f"user_{self.id}"

    def get_primary_promo_group(self):
        """Возвращает промогруппу с максимальным приоритетом."""
        if not self.user_promo_groups:
            return getattr(self, "promo_group", None)

        try:
            # Сортируем по приоритету группы (убывание), затем по ID группы
            # Используем getattr для защиты от ленивой загрузки
            sorted_groups = sorted(
                self.user_promo_groups,
                key=lambda upg: (
                    getattr(upg.promo_group, 'priority', 0) if upg.promo_group else 0,
                    upg.promo_group_id
                ),
                reverse=True
            )

            if sorted_groups and sorted_groups[0].promo_group:
                return sorted_groups[0].promo_group
        except Exception:
            # Если возникла ошибка (например, ленивая загрузка), fallback на старую связь
            pass

        # Fallback на старую связь если новая пустая или возникла ошибка
        return getattr(self, "promo_group", None)

    def get_promo_discount(self, category: str, period_days: Optional[int] = None) -> int:
        primary_group = self.get_primary_promo_group()
        if not primary_group:
            return 0
        return primary_group.get_discount_percent(category, period_days)
    
    def add_balance(self, kopeks: int) -> None:
        self.balance_kopeks += kopeks
    
    def subtract_balance(self, kopeks: int) -> bool:
        if self.balance_kopeks >= kopeks:
            self.balance_kopeks -= kopeks
            return True
        return False


class Subscription(Base):
    __tablename__ = "subscriptions"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, unique=True)
    
    status = Column(String(20), default=SubscriptionStatus.TRIAL.value)
    is_trial = Column(Boolean, default=True)
    is_partner = Column(Boolean, default=False, nullable=False, server_default="false")
    used_trial_failed = Column(Boolean, default=False, nullable=False, server_default="false")
    # Суточный платный доступ из A/B «за 1 ₽»: рекуррент идёт по часам до конца,
    # сбрасывается при первом продлении/перепокупке.
    is_paid_trial = Column(Boolean, default=False, nullable=False, server_default="false")

    start_date = Column(DateTime, default=func.now())
    end_date = Column(DateTime, nullable=False)
    
    traffic_limit_gb = Column(Integer, default=0)
    traffic_used_gb = Column(Float, default=0.0)

    subscription_url = Column(String, nullable=True)
    subscription_crypto_link = Column(String, nullable=True)

    device_limit = Column(Integer, default=1)
    
    connected_squads = Column(JSON, default=list)
    
    autopay_enabled = Column(Boolean, default=False)
    autopay_days_before = Column(Integer, default=1)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    remnawave_short_uuid = Column(String(255), nullable=True, index=True)

    plan_id = Column(Integer, ForeignKey("subscription_plans.id", ondelete="SET NULL"), nullable=True, index=True)
    plan_period_days = Column(Integer, nullable=True)

    # Сквад слота «выделенный IP», пока слот оплачен (status=active). Источник
    # правды — dedicated_ip_slots; копия здесь нужна синхронной сборке сквадов
    # (app/utils/panel_squads.py), которая не ходит в базу.
    dedicated_ip_squad_uuid = Column(String(255), nullable=True)

    user = relationship("User", back_populates="subscription")
    discount_offers = relationship("DiscountOffer", back_populates="subscription")
    temporary_accesses = relationship("SubscriptionTemporaryAccess", back_populates="subscription")
    device_links = relationship("DeviceLink", back_populates="subscription", cascade="all, delete-orphan")
    binding_codes = relationship("DeviceBindingCode", back_populates="subscription", cascade="all, delete-orphan")
    share_tokens = relationship("ShareToken", back_populates="subscription", cascade="all, delete-orphan")
    plan = relationship("SubscriptionPlan", lazy="joined", foreign_keys=[plan_id])

    @property
    def is_legacy(self) -> bool:
        return self.plan_id is None
    
    @property
    def is_active(self) -> bool:
        current_time = datetime.utcnow()
        return (
            self.status == SubscriptionStatus.ACTIVE.value and 
            self.end_date > current_time
        )
    
    @property
    def is_expired(self) -> bool:
        """Проверяет, истёк ли срок подписки"""
        return self.end_date <= datetime.utcnow()

    @property
    def should_be_expired(self) -> bool:
        current_time = datetime.utcnow()
        return (
            self.status == SubscriptionStatus.ACTIVE.value and 
            self.end_date <= current_time
        )

    @property
    def actual_status(self) -> str:
        current_time = datetime.utcnow()
        
        if self.status == SubscriptionStatus.EXPIRED.value:
            return "expired"
        
        if self.status == SubscriptionStatus.DISABLED.value:
            return "disabled"
        
        if self.status == SubscriptionStatus.ACTIVE.value:
            if self.end_date <= current_time:
                return "expired"
            else:
                return "active"
        
        if self.status == SubscriptionStatus.TRIAL.value:
            if self.end_date <= current_time:
                return "expired"
            else:
                return "trial"
        
        return self.status

    @property
    def status_display(self) -> str:
        actual_status = self.actual_status
        current_time = datetime.utcnow()
        
        if actual_status == "expired":
            return "🔴 Истекла"
        elif actual_status == "active":
            if self.is_trial:
                return "🎯 Тестовая"
            else:
                return "🟢 Активна"
        elif actual_status == "disabled":
            return "⚫ Отключена"
        elif actual_status == "trial":
            return "🎯 Тестовая"
        
        return "❓ Неизвестно"

    @property
    def status_emoji(self) -> str:
        actual_status = self.actual_status
        
        if actual_status == "expired":
            return "🔴"
        elif actual_status == "active":
            if self.is_trial:
                return "🎁"
            else:
                return "💎"
        elif actual_status == "disabled":
            return "⚫"
        elif actual_status == "trial":
            return "🎁"
        
        return "❓"

    @property
    def days_left(self) -> int:
        current_time = datetime.utcnow()
        if self.end_date <= current_time:
            return 0
        delta = self.end_date - current_time
        return max(0, delta.days)

    @property
    def time_left_display(self) -> str:
        current_time = datetime.utcnow()
        if self.end_date <= current_time:
            return "истёк"
        
        delta = self.end_date - current_time
        days = delta.days
        hours = delta.seconds // 3600
        minutes = (delta.seconds % 3600) // 60
        
        if days > 0:
            return f"{days} дн."
        elif hours > 0:
            return f"{hours} ч."
        else:
            return f"{minutes} мин."
    
    @property
    def traffic_used_percent(self) -> float:
        if self.traffic_limit_gb == 0: 
            return 0.0
        if self.traffic_limit_gb > 0:
            return min((self.traffic_used_gb / self.traffic_limit_gb) * 100, 100.0)
        return 0.0
    
    def extend_subscription(self, days: int):

        if self.end_date > datetime.utcnow():
            self.end_date = self.end_date + timedelta(days=days)
        else:
            self.end_date = datetime.utcnow() + timedelta(days=days)
    
        if self.status == SubscriptionStatus.EXPIRED.value:
            self.status = SubscriptionStatus.ACTIVE.value
    
    def add_traffic(self, gb: int):
        if self.traffic_limit_gb == 0:  
            return
        self.traffic_limit_gb += gb


class DedicatedIpSlot(Base):
    """Слот пула «выделенный IP»: адрес нашего /24 + сквад панели с одним инбаундом.

    Пул заводится в панели заранее (инбаунд, хост «🔒 Мой IP», сквад на адрес),
    бот только выдаёт слот юзеру и снимает. Статусы:

    * ``free`` — свободен;
    * ``active`` — оплачен до ``paid_until``, сквад у юзера в панели;
    * ``hold`` — не продлён (подписка истекла или IP не оплатили при продлении):
      адрес держим за юзером до ``hold_until``, сквад снят;
    * ``disabled`` — выведен из продажи (адрес забанен и т.п.), бот его не выдаёт.
    """

    __tablename__ = "dedicated_ip_slots"

    STATUS_FREE = "free"
    STATUS_ACTIVE = "active"
    STATUS_HOLD = "hold"
    STATUS_DISABLED = "disabled"

    id = Column(Integer, primary_key=True, index=True)
    slot_no = Column(Integer, nullable=False, unique=True)
    ip = Column(String(64), nullable=False, unique=True)
    squad_uuid = Column(String(255), nullable=False, unique=True)
    host_uuid = Column(String(255), nullable=True)
    status = Column(String(16), nullable=False, default=STATUS_FREE, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    paid_until = Column(DateTime, nullable=True)
    autorenew = Column(Boolean, nullable=False, default=True)
    hold_until = Column(DateTime, nullable=True)
    source = Column(String(32), nullable=True)
    assigned_at = Column(DateTime, nullable=True)
    released_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User")


class DeviceLink(Base):
    __tablename__ = "device_links"

    id = Column(Integer, primary_key=True, index=True)
    subscription_id = Column(Integer, ForeignKey("subscriptions.id"), nullable=False, index=True)
    device_id = Column(String(255), nullable=False, unique=True, index=True)
    linked_at = Column(DateTime, default=func.now())
    # Устройство удалили из ЛК/бота. Строка остаётся: по ней видно, выдавался ли триал.
    revoked_at = Column(DateTime, nullable=True)

    subscription = relationship("Subscription", back_populates="device_links")

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None


class DeviceBindingCode(Base):
    __tablename__ = "device_binding_codes"

    id = Column(Integer, primary_key=True, index=True)
    subscription_id = Column(
        Integer, ForeignKey("subscriptions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    code = Column(String(16), nullable=False, unique=True, index=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    used_at = Column(DateTime, nullable=True)
    used_device_id = Column(String(255), nullable=True)

    subscription = relationship("Subscription", back_populates="binding_codes")


class UserOAuthIdentity(Base):
    """Привязка внешнего аккаунта (Яндекс, VK ID, MAX) к пользователю кабинета.

    Один внешний аккаунт — ровно один пользователь (provider + provider_user_id
    уникальны); у пользователя может быть по аккаунту каждого провайдера.
    """

    __tablename__ = "user_oauth_identities"
    __table_args__ = (
        UniqueConstraint("provider", "provider_user_id", name="uq_user_oauth_identities_provider_uid"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    provider = Column(String(20), nullable=False)
    provider_user_id = Column(String(64), nullable=False)
    # True — регистрация, False — привязка позже, NULL — историческая запись.
    is_registration = Column(Boolean, nullable=True)
    email = Column(String(255), nullable=True)
    display_name = Column(String(255), nullable=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)
    last_login_at = Column(DateTime, default=func.now(), nullable=True)


class ShareToken(Base):
    """Токен страницы «Поделиться доступом» (/s/{token}) + многоразовый share-код.

    Share-код отделён от личных кодов привязки владельца: его ревок не трогает
    device_links, т.е. не разлогинивает ни владельца, ни уже подключённых друзей.
    """

    __tablename__ = "share_tokens"

    id = Column(Integer, primary_key=True, index=True)
    subscription_id = Column(
        Integer, ForeignKey("subscriptions.id", ondelete="CASCADE"), nullable=False, index=True
    )
    token = Column(String(64), nullable=False, unique=True, index=True)
    share_code = Column(String(16), nullable=False, unique=True, index=True)
    activations_count = Column(Integer, nullable=False, default=0)
    max_activations = Column(Integer, nullable=False, default=10)
    revoked_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)

    subscription = relationship("Subscription", back_populates="share_tokens")

    @property
    def is_active(self) -> bool:
        return self.revoked_at is None and self.activations_count < self.max_activations


class UserDailyTrafficUsage(Base):
    __tablename__ = "user_daily_traffic_usage"
    __table_args__ = (
        UniqueConstraint("user_id", "date", name="uq_user_daily_traffic_usage_user_date"),
        Index("ix_user_daily_traffic_usage_user_id", "user_id"),
        Index("ix_user_daily_traffic_usage_date", "date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    date = Column(Date, nullable=False)
    traffic_bytes = Column(BigInteger, nullable=False, default=0)
    created_at = Column(DateTime, default=func.now(), nullable=False)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now(), nullable=False)

    user = relationship("User", backref="daily_traffic_usage")


class DailySubscriptionMetric(Base):
    __tablename__ = "daily_subscription_metrics"
    __table_args__ = (
        UniqueConstraint("date", name="uq_daily_subscription_metrics_date"),
        Index("ix_daily_subscription_metrics_date", "date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    date = Column(Date, nullable=False)
    paid_users_count = Column(Integer, nullable=False, default=0)
    lost_paid_users_count = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=func.now(), nullable=False)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now(), nullable=False)


class UserDailyMetric(Base):
    __tablename__ = "user_daily_metrics"
    __table_args__ = (
        UniqueConstraint("date", name="uq_user_daily_metrics_date"),
        Index("ix_user_daily_metrics_date", "date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    date = Column(Date, nullable=False)
    snapshot_at = Column(DateTime, nullable=False)

    new_users_count = Column(Integer, nullable=False, default=0)
    new_telegram_users_count = Column(Integer, nullable=False, default=0)
    new_bot_users_count = Column(Integer, nullable=False, default=0)
    new_web_users_count = Column(Integer, nullable=False, default=0)
    new_app_users_count = Column(Integer, nullable=False, default=0)
    new_email_users_count = Column(Integer, nullable=False, default=0)
    new_referred_users_count = Column(Integer, nullable=False, default=0)

    total_users_count = Column(Integer, nullable=False, default=0)
    active_users_count = Column(Integer, nullable=False, default=0)
    blocked_users_count = Column(Integer, nullable=False, default=0)
    deleted_users_count = Column(Integer, nullable=False, default=0)

    telegram_users_count = Column(Integer, nullable=False, default=0)
    bot_users_count = Column(Integer, nullable=False, default=0)
    web_users_count = Column(Integer, nullable=False, default=0)
    app_users_count = Column(Integer, nullable=False, default=0)
    email_users_count = Column(Integer, nullable=False, default=0)

    users_with_remnawave_uuid_count = Column(Integer, nullable=False, default=0)
    users_connected_to_vpn_count = Column(Integer, nullable=False, default=0)
    users_without_vpn_connection_count = Column(Integer, nullable=False, default=0)

    users_with_first_topup_count = Column(Integer, nullable=False, default=0)
    users_with_paid_subscription_history_count = Column(Integer, nullable=False, default=0)
    users_with_positive_balance_count = Column(Integer, nullable=False, default=0)
    total_balance_kopeks = Column(BigInteger, nullable=False, default=0)

    referred_users_count = Column(Integer, nullable=False, default=0)
    users_with_referral_code_count = Column(Integer, nullable=False, default=0)
    users_with_custom_referral_commission_count = Column(Integer, nullable=False, default=0)
    qualified_referrers_count = Column(Integer, nullable=False, default=0)
    total_qualified_referrals_count = Column(Integer, nullable=False, default=0)

    mobile_app_users_count = Column(Integer, nullable=False, default=0)
    users_with_tg_user_id_count = Column(Integer, nullable=False, default=0)
    users_with_acquisition_source_count = Column(Integer, nullable=False, default=0)
    users_with_attribution_source_count = Column(Integer, nullable=False, default=0)
    users_with_attribution_campaign_count = Column(Integer, nullable=False, default=0)

    users_with_promo_group_count = Column(Integer, nullable=False, default=0)
    users_with_auto_promo_group_count = Column(Integer, nullable=False, default=0)
    users_with_active_promo_offer_count = Column(Integer, nullable=False, default=0)
    legacy_pricing_users_count = Column(Integer, nullable=False, default=0)
    new_pricing_users_count = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime, default=func.now(), nullable=False)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now(), nullable=False)


class TrialExpiryDailyMetric(Base):
    __tablename__ = "trial_expiry_daily_metrics"
    __table_args__ = (
        UniqueConstraint("date", name="uq_trial_expiry_daily_metrics_date"),
        Index("ix_trial_expiry_daily_metrics_date", "date"),
    )

    id = Column(Integer, primary_key=True, index=True)
    date = Column(Date, nullable=False)
    snapshot_at = Column(DateTime, nullable=False)

    trial_ended_count = Column(Integer, nullable=False, default=0)
    trial_paid_7d_count = Column(Integer, nullable=False, default=0)
    connected_trial_ended_count = Column(Integer, nullable=False, default=0)
    connected_trial_paid_7d_count = Column(Integer, nullable=False, default=0)

    created_at = Column(DateTime, default=func.now(), nullable=False)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now(), nullable=False)


class CabinetOtp(Base):
    """Email-код подтверждения регистрации в веб-кабинете (хранится только HMAC)."""

    __tablename__ = "cabinet_otps"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String(255), nullable=False, index=True)
    hashed_code = Column(String(64), nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=func.now(), nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)


class TrialUsageHash(Base):
    """HMAC device_id / telegram_id стёртых аккаунтов: повторный триал не выдаётся.

    Без связи с пользователем и сырых идентификаторов (crud/trial_usage_hash.py).
    """

    __tablename__ = "trial_usage_hashes"
    __table_args__ = (UniqueConstraint("kind", "hash", name="uq_trial_usage_hashes_kind_hash"),)

    KIND_DEVICE = "device"
    KIND_TELEGRAM = "telegram"

    id = Column(Integer, primary_key=True)
    kind = Column(String(16), nullable=False)
    hash = Column(String(64), nullable=False)
    created_at = Column(DateTime, default=func.now(), nullable=False)


class SubscriptionPlan(Base):
    __tablename__ = "subscription_plans"

    id = Column(Integer, primary_key=True, index=True)
    code = Column(String(16), unique=True, nullable=False, index=True)
    display_name = Column(String(64), nullable=False)
    device_limit = Column(Integer, nullable=False, default=1)
    traffic_limit_gb = Column(Integer, nullable=False, default=0)
    traffic_reset_strategy = Column(String(16), nullable=False, default="NO_RESET")
    custom_app_only = Column(Boolean, nullable=False, default=False, server_default="false")
    priority_support = Column(Boolean, nullable=False, default=False, server_default="false")
    sort_order = Column(Integer, nullable=False, default=0)
    is_active = Column(Boolean, nullable=False, default=True, server_default="true")
    description_md = Column(Text, nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    prices = relationship(
        "SubscriptionPlanPrice",
        back_populates="plan",
        cascade="all, delete-orphan",
        order_by="SubscriptionPlanPrice.period_days",
    )


class SubscriptionPlanPrice(Base):
    __tablename__ = "subscription_plan_prices"
    __table_args__ = (
        UniqueConstraint("plan_id", "period_days", "audience", name="uq_plan_period"),
    )

    id = Column(Integer, primary_key=True, index=True)
    plan_id = Column(
        Integer,
        ForeignKey("subscription_plans.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    period_days = Column(Integer, nullable=False)
    price_kopeks = Column(Integer, nullable=False)
    # Cohort this price applies to: 'all' (everyone), 'legacy' (registered before the
    # new-pricing cutoff), or 'new' (registered at/after it). See plan_pricing_service.
    audience = Column(String(8), nullable=False, default="all", server_default="all")
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    plan = relationship("SubscriptionPlan", back_populates="prices")


class PaymentRoutingLog(Base):
    """Журнал маршрутизации счетов между универсальными шлюзами.

    Одна строка = одно нажатие «Оплатить», независимо от того, удалось ли
    выставить счёт. Источник правды для конверсии по шлюзам: знаменатель —
    requested_gateway, числитель — status == "paid".

    requested_gateway и gateway различаются, когда сработал фолбэк: без этой
    пары конверсию назначенного шлюза посчитать нельзя.
    """

    __tablename__ = "payment_routing_log"

    id = Column(Integer, primary_key=True, index=True)
    # SET NULL, а не CASCADE: удаление пользователя не должно стирать историю
    # платежей, но и не должно падать на внешнем ключе.
    user_id = Column(
        Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True
    )

    source = Column(String(32), nullable=False, index=True)
    amount_kopeks = Column(Integer, nullable=False)

    requested_gateway = Column(String(20), nullable=False, index=True)
    gateway = Column(String(20), nullable=True, index=True)
    status = Column(String(16), nullable=False, default="pending")
    fallback_used = Column(Boolean, nullable=False, default=False)

    weights_json = Column(JSON, nullable=True)
    attempts_json = Column(JSON, nullable=True)

    local_payment_id = Column(Integer, nullable=True)
    external_id = Column(String(255), nullable=True, index=True)
    payment_url = Column(Text, nullable=True)
    expires_at = Column(DateTime, nullable=True)

    transaction_id = Column(
        Integer, ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True
    )
    paid_at = Column(DateTime, nullable=True)
    paid_amount_kopeks = Column(Integer, nullable=True)

    created_at = Column(DateTime, default=func.now(), index=True)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", foreign_keys=[user_id])

    __table_args__ = (
        Index("ix_payment_routing_log_gw_created", "gateway", "created_at"),
        Index("ix_payment_routing_log_user_created", "user_id", "created_at"),
        Index("ix_payment_routing_log_lookup", "gateway", "local_payment_id"),
    )

    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return (
            "<PaymentRoutingLog(id={0}, requested={1}, gateway={2}, "
            "amount={3}\u20bd, status={4})>".format(
                self.id,
                self.requested_gateway,
                self.gateway,
                self.amount_rubles,
                self.status,
            )
        )


class Transaction(Base):
    __tablename__ = "transactions"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    
    type = Column(String(50), nullable=False)
    amount_kopeks = Column(Integer, nullable=False)
    description = Column(Text, nullable=True)
    
    payment_method = Column(String(50), nullable=True)
    external_id = Column(String(255), nullable=True)  
    
    is_completed = Column(Boolean, default=True)
    
    created_at = Column(DateTime, default=func.now())
    completed_at = Column(DateTime, nullable=True)
    
    user = relationship("User", back_populates="transactions")
    
    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100


class BotStarsTopup(Base):
    """Audit log for administrative Telegram Stars deposits to a bot."""

    __tablename__ = "bot_stars_topups"

    id = Column(Integer, primary_key=True, index=True)
    admin_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    admin_telegram_id = Column(BigInteger, nullable=False, index=True)
    bot_id = Column(BigInteger, nullable=False, index=True)
    stars_amount = Column(Integer, nullable=False)
    invoice_payload = Column(String(128), nullable=False, unique=True)
    telegram_payment_charge_id = Column(String(255), nullable=False, unique=True)
    provider_payment_charge_id = Column(String(255), nullable=True)
    created_at = Column(DateTime, nullable=False, default=func.now())

    admin_user = relationship("User", foreign_keys=[admin_user_id])


class RayTransaction(Base):
    """Append-only журнал лучей. Источник правды; User.rays_* — кэш баланса."""
    __tablename__ = "ray_transactions"

    id = Column(Integer, primary_key=True, index=True)
    # Владелец кошелька (реферер, которому начислены лучи).
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    # Знаковая сумма: +N — начисление, −N — списание (списания пока не используются).
    amount = Column(Integer, nullable=False)
    type = Column(String(50), nullable=False)  # значения RayTransactionType
    # Реферал (друг), за покупку которого начислены лучи.
    referral_id = Column(Integer, ForeignKey("users.id"), nullable=True)
    # «payment_id» источника начисления (Transaction.id покупки) — идемпотентность.
    source_transaction_id = Column(
        Integer, ForeignKey("transactions.id"), nullable=True, unique=True
    )
    period_days = Column(Integer, nullable=True)  # период покупки на момент начисления
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, default=func.now())

    user = relationship("User", foreign_keys=[user_id])
    referral = relationship("User", foreign_keys=[referral_id])


class RayPrizeClaim(Base):
    """Заявка на «физический» приз Магазина Наград (техника по заявке).

    Лучи списываются в момент создания заявки (spend_transaction_id) и
    возвращаются при отмене (refund_transaction_id) — холд обратим только
    пока заявка в статусе pending. Призы-подписки заявок не создают —
    активируются сразу.
    """
    __tablename__ = "ray_prize_claims"

    id = Column(Integer, primary_key=True, index=True)  # публичный «№ заявки»
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)

    prize_code = Column(String(32), nullable=False)    # код приза из каталога
    prize_title = Column(String(128), nullable=False)  # название на момент заявки
    cost_rays = Column(Integer, nullable=False)
    # TG-контакт из формы кабинета сайта (в боте не заполняется —
    # там контакт и так известен из telegram_id/username).
    contact = Column(String(255), nullable=True)

    status = Column(
        String(20), nullable=False,
        default=RayPrizeClaimStatus.PENDING.value, index=True,
    )

    spend_transaction_id = Column(Integer, ForeignKey("ray_transactions.id"), nullable=True)
    refund_transaction_id = Column(Integer, ForeignKey("ray_transactions.id"), nullable=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    completed_at = Column(DateTime, nullable=True)
    cancelled_at = Column(DateTime, nullable=True)

    user = relationship("User", foreign_keys=[user_id])
    spend_transaction = relationship("RayTransaction", foreign_keys=[spend_transaction_id])
    refund_transaction = relationship("RayTransaction", foreign_keys=[refund_transaction_id])

    @property
    def is_pending(self) -> bool:
        return self.status == RayPrizeClaimStatus.PENDING.value


class WithdrawalRequest(Base):
    """Заявка на вывод реферальных рублей (кабинет сайта).

    Сумма списывается с баланса в момент создания (debit_transaction_id) и
    возвращается при отклонении (refund_transaction_id). Обрабатывается
    админом вручную из TG-уведомления (кнопки «Выплачено»/«Отклонить»).
    """
    __tablename__ = "withdrawal_requests"

    id = Column(Integer, primary_key=True, index=True)  # публичный «№ заявки»
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)

    amount_kopeks = Column(Integer, nullable=False)
    # Реквизиты для выплаты (TG-юзернейм для связи).
    details = Column(String(255), nullable=False)

    status = Column(
        String(20), nullable=False,
        default=WithdrawalStatus.PENDING.value, index=True,
    )

    debit_transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)
    refund_transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)
    # Telegram id админа, обработавшего заявку.
    processed_by = Column(BigInteger, nullable=True)

    created_at = Column(DateTime, default=func.now())
    processed_at = Column(DateTime, nullable=True)

    user = relationship("User", foreign_keys=[user_id])

    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100

    @property
    def is_pending(self) -> bool:
        return self.status == WithdrawalStatus.PENDING.value


class SubscriptionConversion(Base):
    __tablename__ = "subscription_conversions"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    
    converted_at = Column(DateTime, default=func.now())
    
    trial_duration_days = Column(Integer, nullable=True)
    
    payment_method = Column(String(50), nullable=True)
    
    first_payment_amount_kopeks = Column(Integer, nullable=True)
    
    first_paid_period_days = Column(Integer, nullable=True)
    
    created_at = Column(DateTime, default=func.now())
    
    user = relationship("User", backref="subscription_conversions")
    
    @property
    def first_payment_amount_rubles(self) -> float:
        return (self.first_payment_amount_kopeks or 0) / 100
    
    def __repr__(self):
        return f"<SubscriptionConversion(user_id={self.user_id}, converted_at={self.converted_at})>"


class PromoCode(Base):
    __tablename__ = "promocodes"
    
    id = Column(Integer, primary_key=True, index=True)
    
    code = Column(String(50), unique=True, nullable=False, index=True)
    type = Column(String(50), nullable=False)
    
    balance_bonus_kopeks = Column(Integer, default=0)  
    subscription_days = Column(Integer, default=0) 
    
    max_uses = Column(Integer, default=1)  
    current_uses = Column(Integer, default=0)
    
    valid_from = Column(DateTime, default=func.now())
    valid_until = Column(DateTime, nullable=True)
    
    is_active = Column(Boolean, default=True)

    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    promo_group_id = Column(Integer, ForeignKey("promo_groups.id", ondelete="SET NULL"), nullable=True, index=True)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    uses = relationship("PromoCodeUse", back_populates="promocode")
    promo_group = relationship("PromoGroup")
    
    @property
    def is_valid(self) -> bool:
        now = datetime.utcnow()
        return (
            self.is_active and
            self.current_uses < self.max_uses and
            self.valid_from <= now and
            (self.valid_until is None or self.valid_until >= now)
        )
    
    @property
    def uses_left(self) -> int:
        return max(0, self.max_uses - self.current_uses)


class PromoCodeUse(Base):
    __tablename__ = "promocode_uses"
    
    id = Column(Integer, primary_key=True, index=True)
    promocode_id = Column(Integer, ForeignKey("promocodes.id"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    
    used_at = Column(DateTime, default=func.now())
    
    promocode = relationship("PromoCode", back_populates="uses")
    user = relationship("User")


class ReferralEarning(Base):
    __tablename__ = "referral_earnings"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False)  
    referral_id = Column(Integer, ForeignKey("users.id"), nullable=False)
    
    amount_kopeks = Column(Integer, nullable=False)
    reason = Column(String(100), nullable=False) 
    
    referral_transaction_id = Column(Integer, ForeignKey("transactions.id"), nullable=True)
    
    created_at = Column(DateTime, default=func.now())
    
    user = relationship("User", foreign_keys=[user_id], back_populates="referral_earnings")
    referral = relationship("User", foreign_keys=[referral_id])
    referral_transaction = relationship("Transaction")
    
    @property
    def amount_rubles(self) -> float:
        return self.amount_kopeks / 100


class ReferralContest(Base):
    __tablename__ = "referral_contests"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    prize_text = Column(Text, nullable=True)
    contest_type = Column(String(50), nullable=False, default="referral_paid")
    start_at = Column(DateTime, nullable=False)
    end_at = Column(DateTime, nullable=False)
    daily_summary_time = Column(Time, nullable=False, default=time(hour=12, minute=0))
    daily_summary_times = Column(String(255), nullable=True)  # CSV HH:MM
    timezone = Column(String(64), nullable=False, default="UTC")
    is_active = Column(Boolean, nullable=False, default=True)
    last_daily_summary_date = Column(Date, nullable=True)
    last_daily_summary_at = Column(DateTime, nullable=True)
    final_summary_sent = Column(Boolean, nullable=False, default=False)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    creator = relationship("User", backref="created_referral_contests")
    events = relationship(
        "ReferralContestEvent",
        back_populates="contest",
        cascade="all, delete-orphan",
    )

    def __repr__(self):
        return f"<ReferralContest id={self.id} title='{self.title}'>"


class ReferralContestEvent(Base):
    __tablename__ = "referral_contest_events"
    __table_args__ = (
        UniqueConstraint(
            "contest_id",
            "referral_id",
            name="uq_referral_contest_referral",
        ),
        Index("idx_referral_contest_referrer", "contest_id", "referrer_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    contest_id = Column(Integer, ForeignKey("referral_contests.id", ondelete="CASCADE"), nullable=False)
    referrer_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    referral_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    event_type = Column(String(50), nullable=False)
    amount_kopeks = Column(Integer, nullable=False, default=0)
    occurred_at = Column(DateTime, nullable=False, default=func.now())

    contest = relationship("ReferralContest", back_populates="events")
    referrer = relationship("User", foreign_keys=[referrer_id])
    referral = relationship("User", foreign_keys=[referral_id])

    def __repr__(self):
        return (
            f"<ReferralContestEvent contest={self.contest_id} "
            f"referrer={self.referrer_id} referral={self.referral_id}>"
        )


class GiveawayEntry(Base):
    """Участник розыгрыша: снимок условий на последнюю проверку.

    Условия считаются заново при каждом открытии экрана или нажатии «Проверить»;
    строка хранит последний результат — по ней составляется список участников
    с билетами для итогов. Подписка на канал известна только через Telegram API,
    поэтому без этой записи её на момент итогов не восстановить.
    """
    __tablename__ = "giveaway_entries"
    __table_args__ = (
        UniqueConstraint("giveaway_code", "user_id", name="uq_giveaway_entry_user"),
    )

    id = Column(Integer, primary_key=True, index=True)
    giveaway_code = Column(String(32), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)

    channel_subscribed = Column(Boolean, nullable=False, default=False)
    invited_count = Column(Integer, nullable=False, default=0)
    invited_paid_count = Column(Integer, nullable=False, default=0)
    plan_code = Column(String(16), nullable=True)  # тариф активной платной подписки
    tickets = Column(Integer, nullable=False, default=0)

    checked_at = Column(DateTime, nullable=False, default=func.now())
    created_at = Column(DateTime, default=func.now())

    user = relationship("User", foreign_keys=[user_id])


class ContestTemplate(Base):
    __tablename__ = "contest_templates"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(100), nullable=False)
    slug = Column(String(50), nullable=False, unique=True, index=True)
    description = Column(Text, nullable=True)
    prize_days = Column(Integer, nullable=False, default=1)
    max_winners = Column(Integer, nullable=False, default=1)
    attempts_per_user = Column(Integer, nullable=False, default=1)
    times_per_day = Column(Integer, nullable=False, default=1)
    schedule_times = Column(String(255), nullable=True)  # CSV of HH:MM in local TZ
    cooldown_hours = Column(Integer, nullable=False, default=24)
    payload = Column(JSON, nullable=True)
    is_enabled = Column(Boolean, nullable=False, default=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    rounds = relationship("ContestRound", back_populates="template")


class ContestRound(Base):
    __tablename__ = "contest_rounds"
    __table_args__ = (
        Index("idx_contest_round_status", "status"),
        Index("idx_contest_round_template", "template_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    template_id = Column(Integer, ForeignKey("contest_templates.id", ondelete="CASCADE"), nullable=False)
    starts_at = Column(DateTime, nullable=False)
    ends_at = Column(DateTime, nullable=False)
    status = Column(String(20), nullable=False, default="active")  # active, finished
    payload = Column(JSON, nullable=True)
    winners_count = Column(Integer, nullable=False, default=0)
    max_winners = Column(Integer, nullable=False, default=1)
    attempts_per_user = Column(Integer, nullable=False, default=1)
    message_id = Column(BigInteger, nullable=True)
    chat_id = Column(BigInteger, nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    template = relationship("ContestTemplate", back_populates="rounds")
    attempts = relationship("ContestAttempt", back_populates="round", cascade="all, delete-orphan")


class ContestAttempt(Base):
    __tablename__ = "contest_attempts"
    __table_args__ = (
        UniqueConstraint("round_id", "user_id", name="uq_round_user_attempt"),
        Index("idx_contest_attempt_round", "round_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    round_id = Column(Integer, ForeignKey("contest_rounds.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    answer = Column(Text, nullable=True)
    is_winner = Column(Boolean, nullable=False, default=False)
    created_at = Column(DateTime, default=func.now())

    round = relationship("ContestRound", back_populates="attempts")
    user = relationship("User")


class Squad(Base):
    __tablename__ = "squads"
    
    id = Column(Integer, primary_key=True, index=True)
    
    uuid = Column(String(255), unique=True, nullable=False)
    name = Column(String(255), nullable=False)
    country_code = Column(String(5), nullable=True)
    
    is_available = Column(Boolean, default=True)
    price_kopeks = Column(Integer, default=0) 
    
    description = Column(Text, nullable=True)
    
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    
    @property
    def price_rubles(self) -> float:
        return self.price_kopeks / 100


class ServiceRule(Base):
    __tablename__ = "service_rules"

    id = Column(Integer, primary_key=True, index=True)

    order = Column(Integer, default=0)
    title = Column(String(255), nullable=False)
    
    content = Column(Text, nullable=False)
    
    is_active = Column(Boolean, default=True)
    
    language = Column(String(5), default="ru")
    
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())


class PrivacyPolicy(Base):
    __tablename__ = "privacy_policies"

    id = Column(Integer, primary_key=True, index=True)
    language = Column(String(10), nullable=False, unique=True)
    content = Column(Text, nullable=False)
    is_enabled = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())


class PublicOffer(Base):
    __tablename__ = "public_offers"

    id = Column(Integer, primary_key=True, index=True)
    language = Column(String(10), nullable=False, unique=True)
    content = Column(Text, nullable=False)
    is_enabled = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())


class FaqSetting(Base):
    __tablename__ = "faq_settings"

    id = Column(Integer, primary_key=True, index=True)
    language = Column(String(10), nullable=False, unique=True)
    is_enabled = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())


class FaqPage(Base):
    __tablename__ = "faq_pages"

    id = Column(Integer, primary_key=True, index=True)
    language = Column(String(10), nullable=False, index=True)
    title = Column(String(255), nullable=False)
    content = Column(Text, nullable=False)
    display_order = Column(Integer, default=0, nullable=False)
    is_active = Column(Boolean, default=True, nullable=False)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())


class SystemSetting(Base):
    __tablename__ = "system_settings"

    id = Column(Integer, primary_key=True, index=True)
    key = Column(String(255), unique=True, nullable=False)
    value = Column(Text, nullable=True)
    description = Column(Text, nullable=True)
    
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())


class MonitoringLog(Base):
    __tablename__ = "monitoring_logs"
    
    id = Column(Integer, primary_key=True, index=True)
    
    event_type = Column(String(100), nullable=False)
    
    message = Column(Text, nullable=False)
    data = Column(JSON, nullable=True)
    
    is_success = Column(Boolean, default=True)
    
    created_at = Column(DateTime, default=func.now())


class SentNotification(Base):
    __tablename__ = "sent_notifications"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    subscription_id = Column(Integer, ForeignKey("subscriptions.id", ondelete="CASCADE"), nullable=False)
    notification_type = Column(String(50), nullable=False)
    days_before = Column(Integer, nullable=True)
    created_at = Column(DateTime, default=func.now())

    user = relationship("User", backref="sent_notifications")
    subscription = relationship("Subscription", backref="sent_notifications")


class AndroidRateRequestClick(Base):
    __tablename__ = "android_rate_request_clicks"
    __table_args__ = (
        UniqueConstraint(
            "sent_notification_id",
            name="uq_android_rate_request_clicks_sent_notification_id",
        ),
        Index("ix_android_rate_request_clicks_user_id", "user_id"),
        Index("ix_android_rate_request_clicks_telegram_id", "telegram_id"),
        Index("ix_android_rate_request_clicks_created_at", "created_at"),
    )

    id = Column(Integer, primary_key=True, index=True)
    sent_notification_id = Column(
        Integer,
        ForeignKey("sent_notifications.id", ondelete="SET NULL"),
        nullable=True,
    )
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    telegram_id = Column(BigInteger, nullable=True)
    message_id = Column(Integer, nullable=True)
    callback_query_id = Column(String(255), nullable=True)
    review_url = Column(Text, nullable=False)
    created_at = Column(DateTime, default=func.now(), nullable=False)

    sent_notification = relationship("SentNotification", backref="android_rate_request_clicks")
    user = relationship("User", backref="android_rate_request_clicks")


class InteractiveNotificationLog(Base):
    __tablename__ = "interactive_notification_logs"
    __table_args__ = (
        Index("ix_interactive_notification_logs_slot_key", "slot_key"),
        Index("ix_interactive_notification_logs_user_id", "user_id"),
        Index(
            "ix_interactive_notification_logs_slot_key_user_id",
            "slot_key",
            "user_id",
        ),
        Index("ix_interactive_notification_logs_status", "status"),
    )

    id = Column(Integer, primary_key=True, index=True)
    slot_key = Column(String(50), nullable=False)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
    )
    telegram_id = Column(BigInteger, nullable=True)
    message_id = Column(Integer, nullable=True)
    status = Column(String(50), nullable=False)
    error = Column(Text, nullable=True)
    payload = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)

    user = relationship("User", backref="interactive_notification_logs")


class CabinetNotification(Base):
    __tablename__ = "cabinet_notifications"
    __table_args__ = (
        Index("ix_cabinet_notifications_user_created", "user_id", "created_at"),
        Index("ix_cabinet_notifications_user_unread", "user_id", "is_read"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    type = Column(String(50), nullable=False)
    title = Column(String(255), nullable=True)
    body = Column(Text, nullable=True)
    payload = Column(JSON, nullable=True)
    is_read = Column(Boolean, default=False, nullable=False)
    read_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)

    user = relationship("User", backref="cabinet_notifications")


class Feedback(Base):
    __tablename__ = "feedbacks"
    __table_args__ = (
        UniqueConstraint("event_key", name="uq_feedbacks_event_key"),
        Index("ix_feedbacks_type", "type"),
        Index("ix_feedbacks_user_id", "user_id"),
        Index("ix_feedbacks_subscription_id", "subscription_id"),
    )

    id = Column(Integer, primary_key=True, index=True)
    type = Column(String(50), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    subscription_id = Column(Integer, ForeignKey("subscriptions.id", ondelete="SET NULL"), nullable=True)
    event_key = Column(String(255), nullable=True)
    status = Column(String(50), nullable=False, default="sent")
    message_id = Column(Integer, nullable=True)
    selected_option = Column(String(100), nullable=True)
    answer = Column(Text, nullable=True)
    context = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now(), nullable=False)

    user = relationship("User", back_populates="feedbacks")
    subscription = relationship("Subscription", backref="feedbacks")


class SubscriptionEvent(Base):
    __tablename__ = "subscription_events"

    id = Column(Integer, primary_key=True, index=True)
    event_type = Column(String(50), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    subscription_id = Column(
        Integer, ForeignKey("subscriptions.id", ondelete="SET NULL"), nullable=True
    )
    transaction_id = Column(
        Integer, ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True
    )
    amount_kopeks = Column(Integer, nullable=True)
    currency = Column(String(16), nullable=True)
    message = Column(Text, nullable=True)
    occurred_at = Column(DateTime, nullable=False, default=func.now())
    extra = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=func.now())

    user = relationship("User", backref="subscription_events")
    subscription = relationship("Subscription", backref="subscription_events")
    transaction = relationship("Transaction", backref="subscription_events")


class YearUpsellEvent(Base):
    """A/B «год вместо месяца»: показ экрана, выбор на нём и покупка года с него.

    action: shown / year / month / back / purchase. У purchase заполнен
    transaction_id — это пометка, что покупка года сделана с этого экрана.
    """

    __tablename__ = "year_upsell_events"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    variant = Column(String(16), nullable=True)
    action = Column(String(16), nullable=False)
    plan_code = Column(String(32), nullable=False)
    month_price_kopeks = Column(Integer, nullable=True)
    year_price_kopeks = Column(Integer, nullable=True)
    full_year_price_kopeks = Column(Integer, nullable=True)
    transaction_id = Column(
        Integer, ForeignKey("transactions.id", ondelete="SET NULL"), nullable=True, index=True
    )
    created_at = Column(DateTime, nullable=False, default=func.now())

    __table_args__ = (
        Index("ix_year_upsell_events_action_created", "action", "created_at"),
    )


class RenewalAutopayEvent(Base):
    """A/B «автоплатеж Platega на продлении 1 и 3 месяцев» (Trello #159).

    action: shown (счёт продления показан; variant — группа), click (нажал
    «Автоплатеж»), link (ссылка на подключение выдана), link_error, connected
    (первый платёж прошёл, тариф продлён), charge_ok (очередное списание),
    charge_failed, connect_failed (первый платёж не прошёл), link_expired,
    renew_failed (деньги списаны, продлить не вышло), cancelled (отключил сам
    или банк), disabled (отключили мы: сменил тариф/срок/IP), reminder,
    paid_once / paid_balance (продлил разово счётом / с баланса).
    """

    __tablename__ = "renewal_autopay_events"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    variant = Column(String(16), nullable=True)
    action = Column(String(24), nullable=False)
    plan_code = Column(String(32), nullable=True)
    period_days = Column(Integer, nullable=True)
    price_kopeks = Column(Integer, nullable=True)
    autopay_price_kopeks = Column(Integer, nullable=True)
    amount_kopeks = Column(Integer, nullable=True)
    platega_subscription_id = Column(Integer, nullable=True, index=True)
    details = Column(JSON, nullable=True)
    created_at = Column(DateTime, nullable=False, default=func.now())

    __table_args__ = (
        Index("ix_renewal_autopay_events_action_created", "action", "created_at"),
    )


class DiscountOffer(Base):
    __tablename__ = "discount_offers"
    __table_args__ = (
        Index("ix_discount_offers_user_type", "user_id", "notification_type"),
    )

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    subscription_id = Column(Integer, ForeignKey("subscriptions.id", ondelete="SET NULL"), nullable=True)
    notification_type = Column(String(50), nullable=False)
    discount_percent = Column(Integer, nullable=False, default=0)
    bonus_amount_kopeks = Column(Integer, nullable=False, default=0)
    expires_at = Column(DateTime, nullable=False)
    claimed_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    effect_type = Column(String(50), nullable=False, default="percent_discount")
    extra_data = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    user = relationship("User", back_populates="discount_offers")
    subscription = relationship("Subscription", back_populates="discount_offers")
    logs = relationship("PromoOfferLog", back_populates="offer")


class PromoOfferTemplate(Base):
    __tablename__ = "promo_offer_templates"
    __table_args__ = (
        Index("ix_promo_offer_templates_type", "offer_type"),
    )

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    offer_type = Column(String(50), nullable=False)
    message_text = Column(Text, nullable=False)
    button_text = Column(String(255), nullable=False)
    valid_hours = Column(Integer, nullable=False, default=24)
    discount_percent = Column(Integer, nullable=False, default=0)
    bonus_amount_kopeks = Column(Integer, nullable=False, default=0)
    active_discount_hours = Column(Integer, nullable=True)
    test_duration_hours = Column(Integer, nullable=True)
    test_squad_uuids = Column(JSON, default=list)
    is_active = Column(Boolean, default=True, nullable=False)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    creator = relationship("User")


class SubscriptionTemporaryAccess(Base):
    __tablename__ = "subscription_temporary_access"

    id = Column(Integer, primary_key=True, index=True)
    subscription_id = Column(Integer, ForeignKey("subscriptions.id", ondelete="CASCADE"), nullable=False)
    offer_id = Column(Integer, ForeignKey("discount_offers.id", ondelete="CASCADE"), nullable=False)
    squad_uuid = Column(String(255), nullable=False)
    expires_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, default=func.now())
    deactivated_at = Column(DateTime, nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    was_already_connected = Column(Boolean, default=False, nullable=False)

    subscription = relationship("Subscription", back_populates="temporary_accesses")
    offer = relationship("DiscountOffer")


class PromoOfferLog(Base):
    __tablename__ = "promo_offer_logs"

    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True, index=True)
    offer_id = Column(Integer, ForeignKey("discount_offers.id", ondelete="SET NULL"), nullable=True, index=True)
    action = Column(String(50), nullable=False)
    source = Column(String(100), nullable=True)
    percent = Column(Integer, nullable=True)
    effect_type = Column(String(50), nullable=True)
    details = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=func.now())

    user = relationship("User", back_populates="promo_offer_logs")
    offer = relationship("DiscountOffer", back_populates="logs")

class BroadcastHistory(Base):
    __tablename__ = "broadcast_history"

    id = Column(Integer, primary_key=True, index=True)
    target_type = Column(String(100), nullable=False)
    # Область ботов: leto (основной + зеркала) | all | copycat:<bot_id>
    bot_scope = Column(String(32), nullable=True)
    message_text = Column(Text, nullable=False)  
    has_media = Column(Boolean, default=False)
    media_type = Column(String(20), nullable=True) 
    media_file_id = Column(String(255), nullable=True)
    media_caption = Column(Text, nullable=True)
    total_count = Column(Integer, default=0) 
    sent_count = Column(Integer, default=0)  
    failed_count = Column(Integer, default=0) 
    status = Column(String(50), default="in_progress")
    admin_id = Column(Integer, ForeignKey("users.id")) 
    admin_name = Column(String(255)) 
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    completed_at = Column(DateTime(timezone=True), nullable=True)
    admin = relationship("User", back_populates="broadcasts")


class Poll(Base):
    __tablename__ = "polls"

    id = Column(Integer, primary_key=True, index=True)
    title = Column(String(255), nullable=False)
    description = Column(Text, nullable=True)
    reward_enabled = Column(Boolean, nullable=False, default=False)
    reward_amount_kopeks = Column(Integer, nullable=False, default=0)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now(), nullable=False)

    creator = relationship("User", backref="created_polls", foreign_keys=[created_by])
    questions = relationship(
        "PollQuestion",
        back_populates="poll",
        cascade="all, delete-orphan",
        order_by="PollQuestion.order",
    )
    responses = relationship(
        "PollResponse",
        back_populates="poll",
        cascade="all, delete-orphan",
    )


class PollQuestion(Base):
    __tablename__ = "poll_questions"

    id = Column(Integer, primary_key=True, index=True)
    poll_id = Column(Integer, ForeignKey("polls.id", ondelete="CASCADE"), nullable=False, index=True)
    text = Column(Text, nullable=False)
    order = Column(Integer, nullable=False, default=0)

    poll = relationship("Poll", back_populates="questions")
    options = relationship(
        "PollOption",
        back_populates="question",
        cascade="all, delete-orphan",
        order_by="PollOption.order",
    )
    answers = relationship("PollAnswer", back_populates="question")


class PollOption(Base):
    __tablename__ = "poll_options"

    id = Column(Integer, primary_key=True, index=True)
    question_id = Column(Integer, ForeignKey("poll_questions.id", ondelete="CASCADE"), nullable=False, index=True)
    text = Column(Text, nullable=False)
    order = Column(Integer, nullable=False, default=0)

    question = relationship("PollQuestion", back_populates="options")
    answers = relationship("PollAnswer", back_populates="option")


class PollResponse(Base):
    __tablename__ = "poll_responses"

    id = Column(Integer, primary_key=True, index=True)
    poll_id = Column(Integer, ForeignKey("polls.id", ondelete="CASCADE"), nullable=False, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    sent_at = Column(DateTime, default=func.now(), nullable=False)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    reward_given = Column(Boolean, nullable=False, default=False)
    reward_amount_kopeks = Column(Integer, nullable=False, default=0)

    poll = relationship("Poll", back_populates="responses")
    user = relationship("User", back_populates="poll_responses")
    answers = relationship(
        "PollAnswer",
        back_populates="response",
        cascade="all, delete-orphan",
    )

    __table_args__ = (
        UniqueConstraint("poll_id", "user_id", name="uq_poll_user"),
    )


class PollAnswer(Base):
    __tablename__ = "poll_answers"

    id = Column(Integer, primary_key=True, index=True)
    response_id = Column(Integer, ForeignKey("poll_responses.id", ondelete="CASCADE"), nullable=False, index=True)
    question_id = Column(Integer, ForeignKey("poll_questions.id", ondelete="CASCADE"), nullable=False, index=True)
    option_id = Column(Integer, ForeignKey("poll_options.id", ondelete="CASCADE"), nullable=False, index=True)
    created_at = Column(DateTime, default=func.now(), nullable=False)

    response = relationship("PollResponse", back_populates="answers")
    question = relationship("PollQuestion", back_populates="answers")
    option = relationship("PollOption", back_populates="answers")

    __table_args__ = (
        UniqueConstraint("response_id", "question_id", name="uq_poll_answer_unique"),
    )


class ServerSquad(Base):
    __tablename__ = "server_squads"

    id = Column(Integer, primary_key=True, index=True)

    squad_uuid = Column(String(255), unique=True, nullable=False, index=True)
    
    display_name = Column(String(255), nullable=False)
    
    original_name = Column(String(255), nullable=True)
    
    country_code = Column(String(5), nullable=True)
    
    is_available = Column(Boolean, default=True)
    is_trial_eligible = Column(Boolean, default=False, nullable=False)
    
    price_kopeks = Column(Integer, default=0)
    
    description = Column(Text, nullable=True)
    
    sort_order = Column(Integer, default=0)
    
    max_users = Column(Integer, nullable=True) 
    current_users = Column(Integer, default=0)

    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    allowed_promo_groups = relationship(
        "PromoGroup",
        secondary=server_squad_promo_groups,
        back_populates="server_squads",
        lazy="selectin",
    )
    
    @property
    def price_rubles(self) -> float:
        return self.price_kopeks / 100
    
    @property
    def is_full(self) -> bool:
        if self.max_users is None:
            return False
        return self.current_users >= self.max_users
    
    @property
    def availability_status(self) -> str:
        if not self.is_available:
            return "Недоступен"
        elif self.is_full:
            return "Переполнен"
        else:
            return "Доступен"


class SubscriptionServer(Base):
    __tablename__ = "subscription_servers"
    
    id = Column(Integer, primary_key=True, index=True)
    subscription_id = Column(Integer, ForeignKey("subscriptions.id"), nullable=False)
    server_squad_id = Column(Integer, ForeignKey("server_squads.id"), nullable=False)
    
    connected_at = Column(DateTime, default=func.now())
    
    paid_price_kopeks = Column(Integer, default=0)
    
    subscription = relationship("Subscription", backref="subscription_servers")
    server_squad = relationship("ServerSquad", backref="subscription_servers")


class SupportAuditLog(Base):
    __tablename__ = "support_audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    actor_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    actor_telegram_id = Column(BigInteger, nullable=False)
    is_moderator = Column(Boolean, default=False)
    action = Column(String(50), nullable=False)  # close_ticket, block_user_timed, block_user_perm, unblock_user
    ticket_id = Column(Integer, ForeignKey("tickets.id", ondelete="SET NULL"), nullable=True)
    target_user_id = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    details = Column(JSON, nullable=True)
    created_at = Column(DateTime, default=func.now())

    actor = relationship("User", foreign_keys=[actor_user_id])
    ticket = relationship("Ticket", foreign_keys=[ticket_id])

class UserMessage(Base):
    __tablename__ = "user_messages"
    id = Column(Integer, primary_key=True, index=True)
    message_text = Column(Text, nullable=False)
    is_active = Column(Boolean, default=True)
    sort_order = Column(Integer, default=0)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True) 
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    creator = relationship("User", backref="created_messages")
    
    def __repr__(self):
        return f"<UserMessage(id={self.id}, active={self.is_active}, text='{self.message_text[:50]}...')>"

class WelcomeText(Base):
    __tablename__ = "welcome_texts"

    id = Column(Integer, primary_key=True, index=True)
    text_content = Column(Text, nullable=False)
    is_active = Column(Boolean, default=True)
    is_enabled = Column(Boolean, default=True)
    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    creator = relationship("User", backref="created_welcome_texts")


class PinnedMessage(Base):
    __tablename__ = "pinned_messages"

    id = Column(Integer, primary_key=True, index=True)
    content = Column(Text, nullable=False, default="")
    media_type = Column(String(32), nullable=True)
    media_file_id = Column(String(255), nullable=True)
    send_before_menu = Column(Boolean, nullable=False, server_default="1", default=True)
    send_on_every_start = Column(Boolean, nullable=False, server_default="1", default=True)
    is_active = Column(Boolean, default=True)
    created_by = Column(Integer, ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    creator = relationship("User", backref="pinned_messages")


class AdvertisingCampaign(Base):
    __tablename__ = "advertising_campaigns"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    start_parameter = Column(String(64), nullable=False, unique=True, index=True)
    bonus_type = Column(String(20), nullable=False)

    balance_bonus_kopeks = Column(Integer, default=0)

    subscription_duration_days = Column(Integer, nullable=True)
    subscription_traffic_gb = Column(Integer, nullable=True)
    subscription_device_limit = Column(Integer, nullable=True)
    subscription_squads = Column(JSON, default=list)

    is_active = Column(Boolean, default=True)

    created_by = Column(Integer, ForeignKey("users.id"), nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    registrations = relationship("AdvertisingCampaignRegistration", back_populates="campaign")

    @property
    def is_balance_bonus(self) -> bool:
        return self.bonus_type == "balance"

    @property
    def is_subscription_bonus(self) -> bool:
        return self.bonus_type == "subscription"


class AdvertisingCampaignRegistration(Base):
    __tablename__ = "advertising_campaign_registrations"
    __table_args__ = (
        UniqueConstraint("campaign_id", "user_id", name="uq_campaign_user"),
    )

    id = Column(Integer, primary_key=True, index=True)
    campaign_id = Column(Integer, ForeignKey("advertising_campaigns.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)

    bonus_type = Column(String(20), nullable=False)
    balance_bonus_kopeks = Column(Integer, default=0)
    subscription_duration_days = Column(Integer, nullable=True)

    created_at = Column(DateTime, default=func.now())

    campaign = relationship("AdvertisingCampaign", back_populates="registrations")
    user = relationship("User")

    @property
    def balance_bonus_rubles(self) -> float:
        return (self.balance_bonus_kopeks or 0) / 100


class TicketStatus(Enum):
    OPEN = "open"
    ANSWERED = "answered"
    CLOSED = "closed"
    PENDING = "pending"


class Ticket(Base):
    __tablename__ = "tickets"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    
    title = Column(String(255), nullable=False)
    status = Column(String(20), default=TicketStatus.OPEN.value, nullable=False)
    priority = Column(String(20), default="normal", nullable=False)  # low, normal, high, urgent
    # Блокировка ответов пользователя в этом тикете
    user_reply_block_permanent = Column(Boolean, default=False, nullable=False)
    user_reply_block_until = Column(DateTime, nullable=True)
    
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    closed_at = Column(DateTime, nullable=True)
    # SLA reminders
    last_sla_reminder_at = Column(DateTime, nullable=True)
    
    # Связи
    user = relationship("User", backref="tickets")
    messages = relationship("TicketMessage", back_populates="ticket", cascade="all, delete-orphan")
    
    @property
    def is_open(self) -> bool:
        return self.status == TicketStatus.OPEN.value
    
    @property
    def is_answered(self) -> bool:
        return self.status == TicketStatus.ANSWERED.value
    
    @property
    def is_closed(self) -> bool:
        return self.status == TicketStatus.CLOSED.value
    
    @property
    def is_pending(self) -> bool:
        return self.status == TicketStatus.PENDING.value

    @property
    def is_user_reply_blocked(self) -> bool:
        if self.user_reply_block_permanent:
            return True
        if self.user_reply_block_until:
            try:
                from datetime import datetime
                return self.user_reply_block_until > datetime.utcnow()
            except Exception:
                return True
        return False
    
    @property
    def status_emoji(self) -> str:
        status_emojis = {
            TicketStatus.OPEN.value: "🔴",
            TicketStatus.ANSWERED.value: "🟡", 
            TicketStatus.CLOSED.value: "🟢",
            TicketStatus.PENDING.value: "⏳"
        }
        return status_emojis.get(self.status, "❓")
    
    @property
    def priority_emoji(self) -> str:
        priority_emojis = {
            "low": "🟢",
            "normal": "🟡", 
            "high": "🟠",
            "urgent": "🔴"
        }
        return priority_emojis.get(self.priority, "🟡")
    
    def __repr__(self):
        return f"<Ticket(id={self.id}, user_id={self.user_id}, status={self.status}, title='{self.title[:30]}...')>"


class TicketMessage(Base):
    __tablename__ = "ticket_messages"

    id = Column(Integer, primary_key=True, index=True)
    ticket_id = Column(Integer, ForeignKey("tickets.id", ondelete="CASCADE"), nullable=False)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    
    message_text = Column(Text, nullable=False)
    is_from_admin = Column(Boolean, default=False, nullable=False)
    
    # Для медиа файлов
    has_media = Column(Boolean, default=False)
    media_type = Column(String(20), nullable=True)  # photo, video, document, voice, etc.
    media_file_id = Column(String(255), nullable=True)
    media_caption = Column(Text, nullable=True)
    
    created_at = Column(DateTime, default=func.now())
    
    # Связи
    ticket = relationship("Ticket", back_populates="messages")
    user = relationship("User")
    
    @property
    def is_user_message(self) -> bool:
        return not self.is_from_admin
    
    @property
    def is_admin_message(self) -> bool:
        return self.is_from_admin

    def __repr__(self):
        return f"<TicketMessage(id={self.id}, ticket_id={self.ticket_id}, is_admin={self.is_from_admin}, text='{self.message_text[:30]}...')>"


class WebApiToken(Base):
    __tablename__ = "web_api_tokens"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String(255), nullable=False)
    token_hash = Column(String(128), nullable=False, unique=True, index=True)
    token_prefix = Column(String(32), nullable=False, index=True)
    description = Column(Text, nullable=True)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())
    expires_at = Column(DateTime, nullable=True)
    last_used_at = Column(DateTime, nullable=True)
    last_used_ip = Column(String(64), nullable=True)
    is_active = Column(Boolean, default=True, nullable=False)
    created_by = Column(String(255), nullable=True)

    def __repr__(self) -> str:
        status = "active" if self.is_active else "revoked"
        return f"<WebApiToken id={self.id} name='{self.name}' status={status}>"


class MainMenuButton(Base):
    __tablename__ = "main_menu_buttons"

    id = Column(Integer, primary_key=True, index=True)
    text = Column(String(64), nullable=False)
    action_type = Column(String(20), nullable=False)
    action_value = Column(Text, nullable=False)
    visibility = Column(String(20), nullable=False, default=MainMenuButtonVisibility.ALL.value)
    is_active = Column(Boolean, nullable=False, default=True)
    display_order = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, default=func.now())
    updated_at = Column(DateTime, default=func.now(), onupdate=func.now())

    __table_args__ = (
        Index("ix_main_menu_buttons_order", "display_order", "id"),
    )

    @property
    def action_type_enum(self) -> MainMenuButtonActionType:
        try:
            return MainMenuButtonActionType(self.action_type)
        except ValueError:
            return MainMenuButtonActionType.URL

    @property
    def visibility_enum(self) -> MainMenuButtonVisibility:
        try:
            return MainMenuButtonVisibility(self.visibility)
        except ValueError:
            return MainMenuButtonVisibility.ALL

    def __repr__(self) -> str:
        return (
            f"<MainMenuButton id={self.id} text='{self.text}' "
            f"action={self.action_type} visibility={self.visibility} active={self.is_active}>"
        )


class MenuLayoutHistory(Base):
    """История изменений конфигурации меню."""
    __tablename__ = "menu_layout_history"

    id = Column(Integer, primary_key=True, index=True)
    config_json = Column(Text, nullable=False)  # Полная конфигурация в JSON
    action = Column(String(50), nullable=False)  # update, reset, import
    changes_summary = Column(Text, nullable=True)  # Краткое описание изменений
    user_info = Column(String(255), nullable=True)  # Информация о пользователе/токене
    created_at = Column(DateTime, default=func.now(), index=True)

    __table_args__ = (
        Index("ix_menu_layout_history_created", "created_at"),
    )

    def __repr__(self) -> str:
        return f"<MenuLayoutHistory id={self.id} action='{self.action}' created_at={self.created_at}>"


class ButtonClickLog(Base):
    """Логи кликов по кнопкам меню."""
    __tablename__ = "button_click_logs"

    id = Column(Integer, primary_key=True, index=True)
    button_id = Column(String(100), nullable=False, index=True)  # ID кнопки
    user_id = Column(BigInteger, nullable=True, index=True)  # Telegram id (users.telegram_id не уникален)
    callback_data = Column(String(255), nullable=True)  # callback_data кнопки
    clicked_at = Column(DateTime, default=func.now(), index=True)

    # Дополнительная информация
    button_type = Column(String(20), nullable=True)  # builtin, callback, url, mini_app
    button_text = Column(String(255), nullable=True)  # Текст кнопки на момент клика

    __table_args__ = (
        Index("ix_button_click_logs_button_date", "button_id", "clicked_at"),
        Index("ix_button_click_logs_user_date", "user_id", "clicked_at"),
    )

    def __repr__(self) -> str:
        return f"<ButtonClickLog id={self.id} button='{self.button_id}' user={self.user_id} at={self.clicked_at}>"


class PartnerLinkRedemption(Base):
    __tablename__ = "partner_link_redemptions"

    id = Column(Integer, primary_key=True)
    jti = Column(String(32), unique=True, nullable=False, index=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    subscription_id = Column(
        Integer,
        ForeignKey("subscriptions.id", ondelete="SET NULL"),
        nullable=True,
    )
    sub_until = Column(DateTime, nullable=False)
    redeemed_at = Column(DateTime, default=func.now(), nullable=False)

    def __repr__(self) -> str:
        return f"<PartnerLinkRedemption jti={self.jti} user_id={self.user_id} sub_until={self.sub_until}>"


class AdCampaignVisit(Base):
    __tablename__ = "ad_campaign_visits"

    id = Column(Integer, primary_key=True)
    telegram_id = Column(BigInteger, nullable=False, index=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    raw_payload = Column(String(64), nullable=False)
    source = Column(String(100), nullable=False)
    campaign_id = Column(String(8), nullable=False, index=True)
    is_new_user = Column(Boolean, nullable=False, default=False)
    visited_at = Column(DateTime, nullable=False, default=func.now())


class PriceScheme(Base):
    """Ценовая схема витрины: триал и цены тарифов Solo/Plus/Pro по периодам.

    Цепляется к боту или группе копикетов (бот перебивает группу); у кого схемы
    нет — глобальные цены основного бота по когорте.
    """

    __tablename__ = "price_schemes"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False, unique=True)
    # Длительность триала, дней. NULL — глобальный TRIAL_DURATION_DAYS.
    trial_days = Column(Integer, nullable=True)
    # Цены не ниже минимальных для покупателей (OWNER_PRICE_FLOOR_SCHEME) —
    # у схем ботов владельцев, чтобы не продать подписку по рублю.
    enforce_floor = Column(Boolean, nullable=False, default=False, server_default="false")

    created_at = Column(DateTime, nullable=False, default=func.now())
    updated_at = Column(DateTime, nullable=False, default=func.now(), onupdate=func.now())

    tariffs = relationship(
        "PriceSchemeTariff",
        back_populates="scheme",
        cascade="all, delete-orphan",
        order_by="PriceSchemeTariff.id",
    )

    def __repr__(self) -> str:
        return f"<PriceScheme id={self.id} name={self.name!r}>"


class PriceSchemeTariff(Base):
    """Тариф в схеме: устройства и цены {дней: копейки}."""

    __tablename__ = "price_scheme_tariffs"
    __table_args__ = (UniqueConstraint("scheme_id", "plan_code", name="uq_price_scheme_plan"),)

    id = Column(Integer, primary_key=True)
    scheme_id = Column(
        Integer,
        ForeignKey("price_schemes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    plan_code = Column(String(16), nullable=False)
    # NULL — как у тарифа (subscription_plans.device_limit).
    device_limit = Column(Integer, nullable=True)
    # {"30": 32000, "90": 57000, "360": 156000, "720": 216000}
    period_prices = Column(JSON, nullable=False, default=dict)

    scheme = relationship("PriceScheme", back_populates="tariffs")


class CopycatGroup(Base):
    """Группа копикетов: общие настройки бренда и платежей для своих ботов.

    Поля бренда — значения по умолчанию для ботов группы; бот может перебить
    любое своим полем, а пустое у группы добирается из COPYCAT_* настроек.
    """

    __tablename__ = "copycat_groups"

    id = Column(Integer, primary_key=True)
    name = Column(String(64), nullable=False, unique=True)
    description = Column(Text, nullable=True)

    support = Column(String(255), nullable=True)
    subscription_domain = Column(String(255), nullable=True)
    happ_redirect_template = Column(String(512), nullable=True)
    privacy_url = Column(String(512), nullable=True)
    terms_url = Column(String(512), nullable=True)
    referral_terms_url = Column(String(512), nullable=True)

    # Веса платёжного роутера {"platega": 10, "wata": 1}. Заменяют глобальные
    # целиком: шлюза нет в словаре — он группе не выпадает. NULL — глобальные.
    payment_gateway_weights = Column(JSON, nullable=True)
    # Доля владельца витрины в выручке, %. Остальное — наше. NULL — не задана.
    owner_share_percent = Column(Integer, nullable=True)
    price_scheme_id = Column(
        Integer,
        ForeignKey("price_schemes.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at = Column(DateTime, nullable=False, default=func.now())
    updated_at = Column(DateTime, nullable=False, default=func.now(), onupdate=func.now())

    bots = relationship("CopycatBot", back_populates="group")

    def __repr__(self) -> str:
        return f"<CopycatGroup id={self.id} name={self.name!r}>"


class CopycatBot(Base):
    """Бот-витрина. Источник правды вместо mirror_bots.yaml.

    `telegram_bot_id`, `username` и `title` бот заполняет сам при первой
    регистрации (get_me). Пустое поле бренда берётся у группы.
    """

    __tablename__ = "copycat_bots"

    id = Column(Integer, primary_key=True)
    token = Column(String(128), nullable=False, unique=True)
    telegram_bot_id = Column(BigInteger, nullable=True, unique=True)
    username = Column(String(64), nullable=True, index=True)
    title = Column(String(255), nullable=True)

    group_id = Column(
        Integer,
        ForeignKey("copycat_groups.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    enabled = Column(Boolean, nullable=False, default=True)
    # False — зеркало под основным брендом (бывшее `copycat: false` в yaml).
    is_copycat = Column(Boolean, nullable=False, default=True)

    name = Column(String(255), nullable=True)
    logo = Column(String(255), nullable=True)
    image_url = Column(String(1024), nullable=True)
    privacy_url = Column(String(512), nullable=True)
    terms_url = Column(String(512), nullable=True)
    channel_link = Column(String(512), nullable=True)
    channel_id = Column(String(128), nullable=True)
    support = Column(String(255), nullable=True)
    subscription_domain = Column(String(255), nullable=True)
    happ_redirect_template = Column(String(512), nullable=True)
    referral_terms_url = Column(String(512), nullable=True)
    has_own_app = Column(Boolean, nullable=True)
    rays_enabled = Column(Boolean, nullable=True)

    payment_gateway_weights = Column(JSON, nullable=True)
    # Своя касса AuraPay (имя из AURAPAY_EXTRA_SHOPS); NULL — основная.
    aurapay_shop = Column(String(64), nullable=True)
    # Свой терминал WATA (имя из WATA_EXTRA_TERMINALS); NULL — основной.
    wata_terminal = Column(String(64), nullable=True)
    # Заметка команды, например почему витрину закрыли. Рантайм её не читает,
    # она видна в `scripts.copycats show` и на борде Grafana «Атрибуция Копикэты».
    comment = Column(Text, nullable=True)
    # Кто завёл витрину (бот для владельцев) и его доля, если не как у группы.
    owner_user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    owner_share_percent = Column(Integer, nullable=True)
    # Своя ценовая схема; NULL — как у группы.
    price_scheme_id = Column(
        Integer,
        ForeignKey("price_schemes.id", ondelete="SET NULL"),
        nullable=True,
    )

    created_at = Column(DateTime, nullable=False, default=func.now())
    updated_at = Column(DateTime, nullable=False, default=func.now(), onupdate=func.now())

    group = relationship("CopycatGroup", back_populates="bots")

    def __repr__(self) -> str:
        return f"<CopycatBot id={self.id} @{self.username} tg={self.telegram_bot_id}>"


class BotOwner(Base):
    """Владелец витрин из бота-платформы (OWNER_PLATFORM_BOT_ID).

    Аккаунт владельца — его пользователь в боте-платформе. Его витрины —
    copycat_bots с owner_user_id = user_id.
    """

    __tablename__ = "bot_owners"

    id = Column(Integer, primary_key=True)
    user_id = Column(
        Integer,
        ForeignKey("users.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    # Последний выбранный режим платформы: "owner" | "vpn".
    mode = Column(String(16), nullable=False, default="owner")
    # Ревшара, %. NULL — OWNER_DEFAULT_REVSHARE_PERCENT.
    revshare_percent = Column(Integer, nullable=True)
    trc20_address = Column(String(64), nullable=True)

    created_at = Column(DateTime, nullable=False, default=func.now())
    updated_at = Column(DateTime, nullable=False, default=func.now(), onupdate=func.now())

    user = relationship("User")

    def __repr__(self) -> str:
        return f"<BotOwner id={self.id} user_id={self.user_id} mode={self.mode}>"


class ConstructorStartSource(Base):
    """Откуда пришли в бот-конструктор: метка из ссылки t.me/<бот>?start=<метка>.

    Одна строка на пару (Telegram ID, метка): первый и последний /start с ней
    и число таких /start. Telegram ID тот же, что у пользователя в Leto и у
    владельца витрин в боте-платформе, — по нему склеивается воронка
    «увидел в Leto → открыл конструктор → создал бота → продажи в боте».
    """

    __tablename__ = "constructor_start_sources"

    id = Column(Integer, primary_key=True)
    telegram_id = Column(BigInteger, nullable=False, index=True)
    source = Column(String(64), nullable=False, index=True)
    starts = Column(Integer, nullable=False, default=1)
    first_at = Column(DateTime, nullable=False, default=func.now())
    last_at = Column(DateTime, nullable=False, default=func.now())

    __table_args__ = (
        UniqueConstraint("telegram_id", "source", name="uq_constructor_start_sources_tg_source"),
    )


class OwnerPayout(Base):
    """Заявка владельца витрин на вывод заработка в USDT TRC-20.

    Сумма в рублях — то, что вычитается из доступного баланса (отклонённые
    не вычитаются).
    """

    __tablename__ = "owner_payouts"

    id = Column(Integer, primary_key=True)
    owner_id = Column(
        Integer,
        ForeignKey("bot_owners.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    amount_rub_kopeks = Column(BigInteger, nullable=False)
    amount_usdt = Column(Numeric(18, 2), nullable=False)
    fee_usdt = Column(Numeric(18, 2), nullable=False)
    cbr_rate = Column(Numeric(12, 4), nullable=False)
    rate = Column(Numeric(12, 4), nullable=False)
    trc20_address = Column(String(64), nullable=False)
    # WithdrawalStatus: pending | paid | rejected
    status = Column(String(16), nullable=False, default=WithdrawalStatus.PENDING.value, index=True)
    processed_by = Column(BigInteger, nullable=True)

    created_at = Column(DateTime, nullable=False, default=func.now())
    processed_at = Column(DateTime, nullable=True)

    owner = relationship("BotOwner")

    def __repr__(self) -> str:
        return f"<OwnerPayout id={self.id} owner={self.owner_id} {self.amount_usdt} USDT {self.status}>"
