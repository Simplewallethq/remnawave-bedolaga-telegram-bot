"""Авто-рассылки про бот-конструктор в Leto (Trello #153 / #164).

Две рассылки, обе в 19:00 МСК и один раз на пользователя:

* **платящим** (``constructor_promo_paid``, метка ``leto_mail``) — на 14-й день
  после первой оплаты подписки, если подписка сейчас активна и платная;
* **бесплатникам** (``constructor_promo_free``, метка ``leto_free``) — на 4-й
  день после окончания триала, если было подключение к VPN и не было оплат.

Только Leto — основной бот и зеркала, копикеты мимо. Мимо и те, кто уже
завёл бота в конструкторе.

Не пишем тому, кто сейчас в другой цепочке: A (холодный оффер), B («Горячие»
— выставил счёт и не оплатил), C (вернуть истёкшую подписку), бонус 10₽→100₽.
Если сегодня пользователю уже ушла любая другая авто-рассылка, ждём до
завтра. Пропущенный день (занят, перезапуск бота в 19:00) догоняется в
следующие ``CATCHUP_DAYS`` дней, дальше пользователь уходит в разовую досылку.

Разовая досылка старой базе — тот же слот, но для тех, у кого день рассылки
давно прошёл: не больше ``CONSTRUCTOR_PROMO_BULK_DAILY_LIMIT`` человек в
день на рассылку, пока база не кончится. 0 — досылка выключена. Окна авто и
досылки не пересекаются, так что одному человеку уходит одно сообщение.

Учёт: строка на пользователя в interactive_notification_logs (slot_key
рассылки, payload.mode = auto|bulk) и строка-итог дня ``<slot_key>:<дата>``
без user_id. Клик в конструктор — constructor_start_sources по метке.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import date, datetime, time as datetime_time, timedelta, timezone
from typing import Optional
from zoneinfo import ZoneInfo

from aiogram import Bot
from aiogram.exceptions import TelegramRetryAfter
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.branding.context import use_brand_for_user
from app.branding.filters import is_copycat_recipient, not_copycat_user_clause
from app.config import settings
from app.database.database import AsyncSessionLocal
from app.database.models import (
    BotOwner,
    InteractiveNotificationLog,
    SentNotification,
    Subscription,
    SubscriptionStatus,
    Transaction,
    TransactionType,
    User,
    UserStatus,
)
from app.localization.texts import get_texts
from app.services import constructor_promo_service as promo
from app.utils.bot_registry import bot_for_user

logger = logging.getLogger(__name__)

MSK_TZ = ZoneInfo("Europe/Moscow")


@dataclass(frozen=True)
class Audience:
    name: str
    slot_key: str
    source: str
    # День рассылки — через столько дней (по МСК) после якоря:
    # первой оплаты у платящих, конца триала у бесплатников.
    delay_days: int


PAID = Audience("paid", "constructor_promo_paid", promo.SOURCE_PAID_MAILING, 14)
FREE = Audience("free", "constructor_promo_free", promo.SOURCE_FREE_MAILING, 4)
AUDIENCES = (PAID, FREE)
SLOT_KEY = "constructor_promo"
SLOT_TIME = datetime_time(hour=19, minute=0)

MODE_AUTO = "auto"
MODE_BULK = "bulk"


def _utc_naive(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def msk_day_start_utc(day: date) -> datetime:
    """Начало дня по МСК в naive UTC (так хранятся даты в базе)."""
    return _utc_naive(datetime.combine(day, datetime_time.min, tzinfo=MSK_TZ))


def anchor_bounds(audience: Audience, today: date, mode: str) -> tuple[Optional[datetime], datetime]:
    """Окно якоря [от, до) в naive UTC.

    auto — день рассылки (якорь + delay) в [сегодня − CATCHUP_DAYS, сегодня];
    bulk — день рассылки раньше этого окна.
    """
    catchup = ConstructorPromoMailingService.CATCHUP_DAYS
    newest_anchor_day = today - timedelta(days=audience.delay_days)
    oldest_auto_anchor_day = newest_anchor_day - timedelta(days=catchup)
    if mode == MODE_AUTO:
        return msk_day_start_utc(oldest_auto_anchor_day), msk_day_start_utc(newest_anchor_day + timedelta(days=1))
    return None, msk_day_start_utc(oldest_auto_anchor_day)


class ConstructorPromoMailingService:
    CATCHUP_DAYS = 7
    AUTO_DAILY_LIMIT = 3000
    BATCH_SIZE = 500
    SEND_DELAY_SECONDS = 0.05

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None

    # ------------------------------------------------------------ запуск

    def is_slot(self, slot_key: str) -> bool:
        return slot_key == SLOT_KEY

    def start_daily_run(self, bot: Optional[Bot]) -> None:
        """Из цикла интерактивных уведомлений: досылка может идти долго, поэтому
        в фоне, чтобы не держать поминутные слоты."""
        if not promo.is_enabled():
            logger.info("Рассылки про конструктор выключены (CONSTRUCTOR_PROMO_ENABLED)")
            return
        if bot is None:
            logger.error("Рассылки про конструктор: бот не инициализирован")
            return
        if self._task is not None and not self._task.done():
            logger.warning("Рассылки про конструктор: прошлый прогон ещё идёт, пропускаю")
            return
        self._task = asyncio.create_task(self.run_daily(bot))

    async def run_daily(self, bot: Bot, *, now_utc: Optional[datetime] = None) -> dict[str, dict[str, int]]:
        now_utc = _utc_naive(now_utc or datetime.now(timezone.utc))
        today = now_utc.replace(tzinfo=timezone.utc).astimezone(MSK_TZ).date()
        bulk_limit = max(0, int(settings.CONSTRUCTOR_PROMO_BULK_DAILY_LIMIT or 0))
        totals: dict[str, dict[str, int]] = {}
        for audience in AUDIENCES:
            if not await self._claim_day(audience, today):
                logger.info("Рассылка %s за %s уже была", audience.slot_key, today)
                continue
            counters = {"sent": 0, "failed": 0, "skipped": 0}
            try:
                await self._run_mode(bot, audience, MODE_AUTO, today, now_utc, self.AUTO_DAILY_LIMIT, counters)
                if bulk_limit:
                    await self._run_mode(bot, audience, MODE_BULK, today, now_utc, bulk_limit, counters)
                status, error = "processed", None
            except asyncio.CancelledError:
                await self._finish_day(audience, today, "failed", counters, "cancelled")
                raise
            except Exception as exc:  # noqa: BLE001
                logger.exception("Рассылка %s упала: %s", audience.slot_key, exc)
                status, error = "failed", str(exc)
            await self._finish_day(audience, today, status, counters, error)
            totals[audience.name] = counters
            logger.info("Рассылка %s за %s: %s", audience.slot_key, today, counters)
        return totals

    async def _run_mode(
        self,
        bot: Bot,
        audience: Audience,
        mode: str,
        today: date,
        now_utc: datetime,
        limit: int,
        counters: dict[str, int],
    ) -> None:
        handled = 0
        after_id = 0
        while handled < limit:
            async with AsyncSessionLocal() as db:
                batch = await self.list_candidates(db, audience, mode=mode, today=today, now_utc=now_utc,
                                                   after_id=after_id, limit=self.BATCH_SIZE)
            if not batch:
                return
            for user in batch:
                after_id = user.id
                async with AsyncSessionLocal() as db:
                    reason = await self.blocking_reason(db, audience, user, now_utc=now_utc)
                if reason:
                    counters["skipped"] += 1
                    continue
                if handled >= limit:
                    return
                handled += 1
                sent = await self.send(bot, audience, user, mode=mode, today=today)
                counters["sent" if sent else "failed"] += 1
                await asyncio.sleep(self.SEND_DELAY_SECONDS)

    # ------------------------------------------------------------ кому

    @staticmethod
    def _first_payment_subquery():
        """Первая оплата подписки (без символического 1 ₽ гейта)."""
        paid_at = func.coalesce(Transaction.completed_at, Transaction.created_at)
        return (
            select(Transaction.user_id.label("user_id"), func.min(paid_at).label("anchor_at"))
            .where(
                Transaction.type == TransactionType.SUBSCRIPTION_PAYMENT.value,
                Transaction.is_completed.is_(True),
                Transaction.amount_kopeks > settings.get_trial_paid_offer_price_kopeks(),
            )
            .group_by(Transaction.user_id)
            .subquery()
        )

    @staticmethod
    def _is_bot_owner_clause():
        """Уже завёл бота в конструкторе: аккаунт платформы с тем же Telegram ID."""
        owner_user = aliased(User)
        return exists(
            select(BotOwner.id)
            .join(owner_user, owner_user.id == BotOwner.user_id)
            .where(owner_user.telegram_id == User.telegram_id)
        )

    async def list_candidates(
        self,
        db: AsyncSession,
        audience: Audience,
        *,
        mode: str,
        today: date,
        now_utc: datetime,
        after_id: int = 0,
        limit: int = 500,
    ) -> list[User]:
        """Кандидаты по SQL-условиям; цепочки и «сегодня уже писали» — в blocking_reason."""
        since, until = anchor_bounds(audience, today, mode)
        already = exists(
            select(InteractiveNotificationLog.id).where(
                InteractiveNotificationLog.slot_key == audience.slot_key,
                InteractiveNotificationLog.user_id == User.id,
            )
        )
        query = (
            select(User)
            .join(Subscription, Subscription.user_id == User.id)
            .where(
                User.id > after_id,
                User.telegram_id.isnot(None),
                User.status == UserStatus.ACTIVE.value,
                not_copycat_user_clause(),
                or_(User.bot_id.is_(None), User.bot_id != int(settings.OWNER_PLATFORM_BOT_ID or 0)),
                ~already,
                ~self._is_bot_owner_clause(),
            )
        )
        if audience is PAID:
            first_payment = self._first_payment_subquery()
            anchor = first_payment.c.anchor_at
            query = query.join(first_payment, first_payment.c.user_id == User.id).where(
                Subscription.status == SubscriptionStatus.ACTIVE.value,
                Subscription.end_date > now_utc,
                Subscription.is_trial.is_(False),
                Subscription.is_paid_trial.is_(False),
                Subscription.is_partner.is_(False),
            )
        else:
            anchor = Subscription.end_date
            query = query.where(
                or_(Subscription.is_trial.is_(True), Subscription.is_paid_trial.is_(True)),
                Subscription.end_date <= now_utc,
                User.has_connected_to_vpn.is_(True),
                User.has_had_paid_subscription.isnot(True),
                User.has_made_first_topup.isnot(True),
            )
        query = query.where(anchor < until)
        if since is not None:
            query = query.where(anchor >= since)
        result = await db.execute(query.order_by(User.id.asc()).limit(limit))
        return list(result.scalars().unique().all())

    async def blocking_reason(
        self,
        db: AsyncSession,
        audience: Audience,
        user: User,
        *,
        now_utc: datetime,
    ) -> Optional[str]:
        """Почему не пишем сегодня; None — можно."""
        from app.services.cold_solo_offer_service import cold_solo_offer_service
        from app.services.expired_subscription_offer_service import expired_subscription_offer_service
        from app.services.hot_invoice_offer_service import hot_invoice_offer_service
        from app.services.vpn_deposit_bonus_service import vpn_deposit_bonus_service

        if is_copycat_recipient(user):
            return "copycat"
        if audience is FREE and await cold_solo_offer_service.has_paid(db, user):
            return "paid"
        if await self.got_other_mailing_today(db, user.id, now_utc=now_utc):
            return "other_mailing_today"
        if await cold_solo_offer_service.get_active_offer(db, user.id) is not None:
            return "sequence_a"
        if await hot_invoice_offer_service.get_active_campaign_payment_id(db, user_id=user.id, now_utc=now_utc):
            return "sequence_b"
        if await hot_invoice_offer_service.has_unpaid_invoice_since(
            db, user_id=user.id, since=now_utc - timedelta(days=7)
        ):
            return "sequence_b"
        if await self._has_recent_touch(
            db, user.id, expired_subscription_offer_service.SLOT_KEYS, since=now_utc - timedelta(days=7, hours=2)
        ):
            return "sequence_c"
        if await vpn_deposit_bonus_service.get_payable_campaign_metadata(db, user.id, now_utc=now_utc):
            return "deposit_bonus"
        return None

    async def got_other_mailing_today(self, db: AsyncSession, user_id: int, *, now_utc: datetime) -> bool:
        today = now_utc.replace(tzinfo=timezone.utc).astimezone(MSK_TZ).date()
        day_start = msk_day_start_utc(today)
        day_end = msk_day_start_utc(today + timedelta(days=1))
        own_keys = tuple(audience.slot_key for audience in AUDIENCES)
        interactive = await db.scalar(
            select(InteractiveNotificationLog.id)
            .where(
                InteractiveNotificationLog.user_id == user_id,
                InteractiveNotificationLog.slot_key.notin_(own_keys),
                InteractiveNotificationLog.status.in_(("sent", "queued")),
                InteractiveNotificationLog.created_at >= day_start,
                InteractiveNotificationLog.created_at < day_end,
            )
            .limit(1)
        )
        if interactive is not None:
            return True
        reminder = await db.scalar(
            select(SentNotification.id)
            .where(
                SentNotification.user_id == user_id,
                SentNotification.created_at >= day_start,
                SentNotification.created_at < day_end,
            )
            .limit(1)
        )
        return reminder is not None

    @staticmethod
    async def _has_recent_touch(db: AsyncSession, user_id: int, slot_keys, *, since: datetime) -> bool:
        found = await db.scalar(
            select(InteractiveNotificationLog.id)
            .where(
                InteractiveNotificationLog.user_id == user_id,
                InteractiveNotificationLog.slot_key.in_(tuple(slot_keys)),
                InteractiveNotificationLog.status == "sent",
                InteractiveNotificationLog.created_at >= since,
            )
            .limit(1)
        )
        return found is not None

    # ------------------------------------------------------------ что

    def build_message(self, audience: Audience, user: User) -> tuple[str, InlineKeyboardMarkup]:
        """Текст и кнопки в бренде получателя (вызывать внутри use_brand_for_user)."""
        texts = get_texts(getattr(user, "language", None) or "ru")
        percent = promo.owner_percent()
        url = promo.promo_url(audience.source)
        if audience is PAID:
            text = texts.t(
                "CONSTRUCTOR_PROMO_PAID_MAILING",
                "🚀 <b>Свой VPN-бот — бесплатно за 5 минут</b>\n\n"
                "Ты уже знаешь, что {brand} работает. Запусти такой же VPN-бот под своим брендом: "
                "серверы, протоколы и приём оплат — на нас, а тебе {percent}% с каждой оплаты.\n\n"
                "Подойдёт, если у тебя есть канал, чат или просто много знакомых, которым нужен VPN.",
            ).format(brand=self._brand_name(), percent=percent)
            rows = [[InlineKeyboardButton(
                text=texts.t("CONSTRUCTOR_PROMO_PAID_MAILING_BUTTON", "🚀 Создать свой VPN-бот"), url=url
            )]]
        else:
            from app.utils.user_utils import get_effective_referral_commission_percent

            text = texts.t(
                "CONSTRUCTOR_PROMO_FREE_MAILING",
                "💸 <b>Не хочешь платить за VPN? Пусть он платит тебе</b>\n\n"
                "Два способа:\n\n"
                "👥 <b>Позови друзей</b> — {referral_percent}% с каждой их оплаты идут тебе на баланс. "
                "Можно оплатить ими свою подписку или вывести на карту.\n\n"
                "🚀 <b>Запусти свой VPN-бот</b> — под своим брендом, бесплатно, за 5 минут. "
                "Серверы, протоколы и приём оплат на нас, тебе {percent}% с каждой оплаты. "
                "Подойдёт, если есть канал или чат.",
            ).format(referral_percent=get_effective_referral_commission_percent(user), percent=percent)
            rows = [
                [InlineKeyboardButton(
                    text=texts.t("CONSTRUCTOR_PROMO_FREE_MAILING_REFERRAL_BUTTON", "👥 Моя ссылка для друзей"),
                    callback_data="referral",
                )],
                [InlineKeyboardButton(
                    text=texts.t("CONSTRUCTOR_PROMO_FREE_MAILING_BUTTON", "🚀 Свой VPN-бот — {percent}%").format(
                        percent=percent
                    ),
                    url=url,
                )],
            ]
        return text, InlineKeyboardMarkup(inline_keyboard=rows)

    @staticmethod
    def _brand_name() -> str:
        from app.branding.context import current_brand

        return current_brand().name or "Leto"

    # ------------------------------------------------------------ отправка

    async def send(self, bot: Bot, audience: Audience, user: User, *, mode: str, today: date) -> bool:
        """Отправить одному. Строка лога пишется до отправки (queued), чтобы
        повторный прогон не написал второй раз даже после сбоя посередине."""
        payload = {"mode": mode, "run_date": today.isoformat(), "source": audience.source}
        async with AsyncSessionLocal() as db:
            log = InteractiveNotificationLog(
                slot_key=audience.slot_key,
                user_id=user.id,
                telegram_id=user.telegram_id,
                status="queued",
                payload=payload,
            )
            db.add(log)
            await db.commit()
            log_id = log.id

        status, message_id, error = "failed", None, None
        try:
            with use_brand_for_user(user):
                text, keyboard = self.build_message(audience, user)
                target = bot_for_user(user, bot)
                for attempt in range(2):
                    try:
                        message = await target.send_message(
                            int(user.telegram_id), text, parse_mode="HTML", reply_markup=keyboard
                        )
                        break
                    except TelegramRetryAfter as exc:
                        if attempt:
                            raise
                        await asyncio.sleep(exc.retry_after + 1)
            status, message_id = "sent", message.message_id
        except Exception as exc:  # noqa: BLE001 - заблокировал бота и т.п.: второй раз не пишем
            error = str(exc)[:500]
            logger.info("Рассылка %s: не доставлено %s: %s", audience.slot_key, user.telegram_id, exc)

        async with AsyncSessionLocal() as db:
            await db.execute(
                update(InteractiveNotificationLog)
                .where(InteractiveNotificationLog.id == log_id)
                .values(status=status, message_id=message_id, error=error)
            )
            await db.commit()
        return status == "sent"

    # ------------------------------------------------------------ итог дня

    @staticmethod
    def _day_key(audience: Audience, today: date) -> str:
        return f"{audience.slot_key}:{today.isoformat()}"

    async def _claim_day(self, audience: Audience, today: date) -> bool:
        """Строка-итог дня; есть — сегодня уже запускали (перезапуск бота)."""
        key = self._day_key(audience, today)
        async with AsyncSessionLocal() as db:
            existing = await db.scalar(
                select(InteractiveNotificationLog.id)
                .where(InteractiveNotificationLog.slot_key == key, InteractiveNotificationLog.user_id.is_(None))
                .limit(1)
            )
            if existing is not None:
                return False
            db.add(InteractiveNotificationLog(slot_key=key, status="running", payload={"run_date": today.isoformat()}))
            await db.commit()
            return True

    async def _finish_day(
        self, audience: Audience, today: date, status: str, counters: dict[str, int], error: Optional[str]
    ) -> None:
        async with AsyncSessionLocal() as db:
            await db.execute(
                update(InteractiveNotificationLog)
                .where(
                    InteractiveNotificationLog.slot_key == self._day_key(audience, today),
                    InteractiveNotificationLog.user_id.is_(None),
                )
                .values(
                    status=status,
                    error=error,
                    payload={
                        "run_date": today.isoformat(),
                        **counters,
                        "completed_at": datetime.utcnow().isoformat(),
                    },
                )
            )
            await db.commit()


constructor_promo_mailing_service = ConstructorPromoMailingService()
