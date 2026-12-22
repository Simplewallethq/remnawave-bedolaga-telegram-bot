import logging
from html import escape

from sqlalchemy.ext.asyncio import AsyncSession
from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from app.config import settings
from app.branding.context import use_brand_for_user
from app.database.crud.user import add_user_balance, get_user_by_id
from app.database.crud.referral import create_referral_earning
from app.database.models import UserStatus
from app.localization.texts import get_texts
from app.services import constructor_promo_service as constructor_promo
from app.utils.bot_registry import bot_for_user
from app.utils.user_utils import get_effective_referral_commission_percent

logger = logging.getLogger(__name__)

# Порог суммарных пополнений реферала, после превышения которого он засчитывается
# в счётчик "качественных" рефералов партнёра (1000₽). Используется для будущей
# партнёрской программы и системы достижений.
REFERRAL_QUALIFIED_TOPUP_THRESHOLD_KOPEKS = 100_000


async def send_referral_notification(
    bot: Bot,
    user_id: int,
    message: str,
    reply_markup: InlineKeyboardMarkup | None = None,
):
    try:
        await bot.send_message(
            user_id,
            message,
            parse_mode="HTML",
            reply_markup=reply_markup,
        )
        logger.info(f"✅ Уведомление отправлено пользователю {user_id}")
    except Exception as e:
        logger.error(f"❌ Ошибка отправки уведомления пользователю {user_id}: {e}")


def get_referral_link_keyboard(constructor_url: str | None = None) -> InlineKeyboardMarkup:
    rows = [[InlineKeyboardButton(text="🔗 Моя ссылка", callback_data="referral")]]
    if constructor_url:
        rows.append([InlineKeyboardButton(text="🚀 Свой VPN-бот", url=constructor_url)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


async def process_referral_registration(
    db: AsyncSession,
    new_user_id: int,
    referrer_id: int,
    bot: Bot = None
):
    try:
        new_user = await get_user_by_id(db, new_user_id)
        referrer = await get_user_by_id(db, referrer_id)

        if not new_user or not referrer:
            logger.error(f"Пользователи не найдены: new_user_id={new_user_id}, referrer_id={referrer_id}")
            return False

        if new_user.referred_by_id != referrer_id:
            logger.error(f"Пользователь {new_user_id} не привязан к рефереру {referrer_id}")
            return False

        try:
            from app.services.referral_contest_service import referral_contest_service

            await referral_contest_service.on_referral_registration(db, new_user_id)
        except Exception as exc:
            logger.debug("Не удалось записать конкурсную регистрацию: %s", exc)

        commission_percent = get_effective_referral_commission_percent(referrer)

        try:
            from app.services.cabinet_notification_service import (
                CabinetNotificationType,
                notify,
            )

            await notify(
                db,
                user_id=referrer.id,
                type=CabinetNotificationType.REFERRAL_JOINED,
                payload={
                    "referralName": new_user.full_name,
                    "commissionPercent": commission_percent,
                },
            )
        except Exception as exc:
            logger.warning(
                "Не удалось создать уведомление кабинета о новом реферале для %s: %s",
                referrer.id,
                exc,
            )

        if bot:
            referrer_name = escape(referrer.full_name or "друга")
            new_user_name = escape(new_user.full_name or "Пользователь")
            # Реферер и реферал могут сидеть в разных ботах (код рефералки
            # общий): каждому пишем из его бота и в его бренде.
            with use_brand_for_user(new_user):
                referral_notification = get_texts(getattr(new_user, "language", None)).t(
                    "REFERRAL_WELCOME_NOTIFICATION",
                    "🎉 <b>С прибытием!</b>\n"
                    "Ты пришёл по приглашению {referrer_name}. "
                    "Осваивайся — 3 дня VPN уже твои.",
                ).format(referrer_name=referrer_name)
                await send_referral_notification(
                    bot_for_user(new_user, bot), new_user.telegram_id, referral_notification,
                )

            with use_brand_for_user(referrer):
                inviter_notification = get_texts(getattr(referrer, "language", None)).t(
                    "REFERRAL_INVITER_NEW_NOTIFICATION",
                    "👥 <b>+1 в команду</b>\n"
                    "{new_user_name} пришёл по твоей ссылке — теперь тебе капает "
                    "{commission_percent}% с каждого его платежа. Деньги можно вывести "
                    "на карту (от {min_withdrawal}₽) или потратить на подписку.\n"
                    "Позови ещё — ссылка та же.",
                ).format(
                    new_user_name=new_user_name,
                    commission_percent=commission_percent,
                    min_withdrawal=settings.REFERRAL_WITHDRAWAL_MIN_RUBLES,
                )
                await send_referral_notification(
                    bot_for_user(referrer, bot),
                    referrer.telegram_id,
                    inviter_notification,
                    reply_markup=get_referral_link_keyboard(),
                )

        logger.info(f"✅ Зарегистрирован реферал {new_user_id} для {referrer_id}.")
        return True

    except Exception as e:
        logger.error(f"Ошибка обработки реферальной регистрации: {e}")
        return False


async def process_referral_topup(
    db: AsyncSession,
    user_id: int,
    topup_amount_kopeks: int,
    bot: Bot = None
):
    try:
        user = await get_user_by_id(db, user_id)
        if not user or not user.referred_by_id:
            logger.info(f"Пользователь {user_id} не является рефералом")
            return True

        referrer = await get_user_by_id(db, user.referred_by_id)
        if not referrer:
            logger.error(f"Реферер {user.referred_by_id} не найден")
            return False

        # Накопительная сумма пополнений реферала и счётчик "качественных" рефералов
        # партнёра (внёсших суммарно более 1000₽). Данные сохраняются для будущей
        # партнёрской программы и системы достижений (пока нигде не отображаются).
        previous_total = user.referral_total_topup_kopeks or 0
        new_total = previous_total + topup_amount_kopeks
        user.referral_total_topup_kopeks = new_total

        newly_qualified = (
            previous_total <= REFERRAL_QUALIFIED_TOPUP_THRESHOLD_KOPEKS < new_total
        )
        if newly_qualified and referrer.status != UserStatus.ERASED.value:
            referrer.qualified_referrals_count = (referrer.qualified_referrals_count or 0) + 1

        if not user.has_made_first_topup:
            user.has_made_first_topup = True

        await db.commit()

        if newly_qualified:
            logger.info(
                "⭐ Реферал %s превысил порог %s₽ по сумме пополнений; счётчик партнёра %s = %s",
                user.telegram_id,
                REFERRAL_QUALIFIED_TOPUP_THRESHOLD_KOPEKS / 100,
                referrer.telegram_id,
                referrer.qualified_referrals_count,
            )

        commission_percent = get_effective_referral_commission_percent(referrer)
        commission_amount = int(topup_amount_kopeks * commission_percent / 100)

        # Стёртому рефереру доходы не начисляются: учёт реферала выше сохраняется.
        if commission_amount <= 0 or referrer.status == UserStatus.ERASED.value:
            return True

        await add_user_balance(
            db,
            referrer,
            commission_amount,
            f"Комиссия {commission_percent}% с пополнения {user.full_name}",
            bot=bot,
        )

        await create_referral_earning(
            db=db,
            user_id=referrer.id,
            referral_id=user.id,
            amount_kopeks=commission_amount,
            reason="referral_commission",
        )

        logger.info(
            "💰 Реферальная комиссия: %s получил %s₽ с пополнения реферала %s",
            referrer.telegram_id,
            commission_amount / 100,
            user.telegram_id,
        )

        try:
            from app.services.cabinet_notification_service import (
                CabinetNotificationType,
                notify,
            )

            await notify(
                db,
                user_id=referrer.id,
                type=CabinetNotificationType.REFERRAL_COMMISSION,
                payload={
                    "amountKopeks": commission_amount,
                    "percent": commission_percent,
                    "fromName": user.full_name,
                },
            )
        except Exception as exc:
            logger.warning(
                "Не удалось создать уведомление кабинета о комиссии для %s: %s",
                referrer.id,
                exc,
            )

        if bot:
            referral_name = escape(user.full_name or "Реферал")
            with use_brand_for_user(referrer):
                commission_notification = get_texts(getattr(referrer, "language", None)).t(
                    "REFERRAL_COMMISSION_NOTIFICATION",
                    "💰 <b>+{amount}</b>\n"
                    "{referral_name} оплатил — твои {commission_percent}% уже на балансе. "
                    "Накопишь {min_withdrawal}₽ — выведешь на карту.\n\n"
                    "Зови ещё друзей и зарабатывай больше.",
                ).format(
                    amount=settings.format_price(commission_amount),
                    referral_name=referral_name,
                    commission_percent=commission_percent,
                    min_withdrawal=settings.REFERRAL_WITHDRAWAL_MIN_RUBLES,
                )
                constructor_url = None
                if constructor_promo.is_shown_in_current_brand():
                    constructor_url = constructor_promo.promo_url(constructor_promo.SOURCE_REFERRAL_NOTIFY)
                    commission_notification += "\n\n" + get_texts(getattr(referrer, "language", None)).t(
                        "CONSTRUCTOR_PROMO_NOTIFY_TEXT",
                        "🚀 Есть канал или чат? Со своим VPN-ботом будешь получать {percent}% "
                        "со всех клиентов. Запуск за 5 минут.",
                    ).format(percent=constructor_promo.owner_percent())
                await send_referral_notification(
                    bot_for_user(referrer, bot),
                    referrer.telegram_id,
                    commission_notification,
                    reply_markup=get_referral_link_keyboard(constructor_url),
                )

        return True

    except Exception as e:
        logger.error(f"Ошибка обработки пополнения реферала: {e}")
        return False
