from typing import List, Optional
from urllib.parse import quote
from aiogram import types
from aiogram.enums import ButtonStyle
from aiogram.types import CopyTextButton, InlineKeyboardMarkup, InlineKeyboardButton
from datetime import datetime, timezone
from app.database.models import User
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings, PERIOD_PRICES, TRAFFIC_PRICES, HAPP_APP_DOWNLOAD_LINK_IOS
from app.utils.formatters import format_days_declension
from app.localization.loader import DEFAULT_LANGUAGE
from app.localization.texts import get_texts
from app.utils.install_referrer import build_personal_play_link
from app.branding.context import current_bot_id, current_brand
from app.branding.apps import HAPP_ANDROID_PLAY_URL, HAPP_WINDOWS_DOWNLOAD_URL
from app.utils.miniapp_buttons import build_miniapp_or_callback_button
from app.utils.pricing_utils import (
    format_period_description,
    apply_percentage_discount,
    calculate_prorated_price,
    get_remaining_months,
)
from app.utils.price_display import PriceInfo, format_price_button
from app.utils.subscription_utils import (
    get_display_subscription_link,
    get_happ_cryptolink_redirect_link,
    get_incy_button_url,
    is_ios_device_type,
)
import logging

logger = logging.getLogger(__name__)

PLATEGA_SUBSCRIPTION_LIMIT_TO_USERNAMES = False
PLATEGA_SUBSCRIPTION_TEST_USERNAMES = frozenset(
    {"fake_me_x", "cheechgodx", "shakestars"}
)

MAIN_MENU_CUSTOM_EMOJI_IDS = {
    "connect": "6030597532030081221",
    "devices": "6021859429656304791",
    "subscription": "6021582331251268218",
    "referral": "6030462253445160459",
    "support": "6023911174188308145",
    "profile": "6021659919835469581",
    "admin": "6024048192234985393",
    "giveaway": "5999157327746309135",
}


def _premium_button_label(
    text: str,
    use_premium_emoji: bool,
    *fallback_prefixes: str,
) -> str:
    if not use_premium_emoji:
        return text
    stripped = text.lstrip()
    for prefix in fallback_prefixes:
        if stripped.startswith(prefix):
            return stripped[len(prefix):].lstrip()
    return text


def can_use_platega_subscription(username: Optional[str]) -> bool:
    if not PLATEGA_SUBSCRIPTION_LIMIT_TO_USERNAMES:
        return True
    normalized_username = (username or "").strip().lstrip("@").lower()
    return normalized_username in PLATEGA_SUBSCRIPTION_TEST_USERNAMES


async def get_main_menu_keyboard_async(
    db: AsyncSession,
    language: str = DEFAULT_LANGUAGE,
    is_admin: bool = False,
    has_had_paid_subscription: bool = False,
    has_active_subscription: bool = False,
    subscription_is_active: bool = False,
    balance_kopeks: int = 0,
    subscription=None,
    show_resume_checkout: bool = False,
    has_saved_cart: bool = False,
    *,
    is_moderator: bool = False,
    custom_buttons: Optional[list[InlineKeyboardButton]] = None,
    user=None,  # Добавляем параметр пользователя для получения данных
) -> InlineKeyboardMarkup:
    """
    Асинхронная версия get_main_menu_keyboard с поддержкой конструктора меню.

    Если MENU_LAYOUT_ENABLED=True, использует конфигурацию из БД.
    Иначе делегирует в синхронную версию.
    """
    if settings.MENU_LAYOUT_ENABLED:
        from app.services.menu_layout_service import MenuLayoutService, MenuContext
        from datetime import datetime

        # Получаем данные для плейсхолдеров
        subscription_days_left = 0
        traffic_used_gb = 0.0
        traffic_left_gb = 0.0
        referral_count = 0
        referral_earnings_kopeks = 0
        registration_days = 0
        promo_group_id = None
        has_autopay = False
        username = ""

        # Заполняем данными из подписки
        if subscription:
            # Дни до окончания подписки
            if hasattr(subscription, 'days_left'):
                # Используем свойство из модели, которое правильно вычисляет дни в UTC
                subscription_days_left = subscription.days_left
            elif hasattr(subscription, 'end_date') and subscription.end_date:
                # Fallback: вычисляем вручную, используя UTC
                now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
                days_left = (subscription.end_date - now_utc).days
                subscription_days_left = max(0, days_left)
            
            # Трафик
            if hasattr(subscription, 'traffic_used_gb'):
                traffic_used_gb = subscription.traffic_used_gb or 0.0
            
            if hasattr(subscription, 'traffic_limit_gb') and subscription.traffic_limit_gb:
                traffic_left_gb = max(0, subscription.traffic_limit_gb - (subscription.traffic_used_gb or 0))
            
            # Автоплатеж
            if hasattr(subscription, 'autopay_enabled'):
                has_autopay = subscription.autopay_enabled

        # Получаем данные пользователя
        if user:
            # Имя пользователя
            if hasattr(user, 'username') and user.username:
                username = user.username
            elif hasattr(user, 'first_name') and user.first_name:
                username = user.first_name
            
            # Дни с регистрации
            if hasattr(user, 'created_at') and user.created_at:
                now_utc = datetime.now(timezone.utc).replace(tzinfo=None)
                registration_days = (now_utc - user.created_at).days
            
            # ID промо-группы
            if hasattr(user, 'promo_group_id'):
                promo_group_id = user.promo_group_id

        # Получаем данные о рефералах из БД (если нужно)
        try:
            from app.database.crud.referral import get_user_referral_stats
            if user and hasattr(user, 'id'):
                referral_data = await get_user_referral_stats(db, user.id)
                if referral_data:
                    referral_count = referral_data.get('invited_count', 0)
                    referral_earnings_kopeks = referral_data.get('total_earned_kopeks', 0)
        except Exception as e:
            logger.error(f"Error getting referral data: {e}")

        context = MenuContext(
            language=language,
            is_admin=is_admin,
            is_moderator=is_moderator,
            has_active_subscription=has_active_subscription,
            subscription_is_active=subscription_is_active,
            has_had_paid_subscription=has_had_paid_subscription,
            balance_kopeks=balance_kopeks,
            subscription=subscription,
            show_resume_checkout=show_resume_checkout,
            has_saved_cart=has_saved_cart,
            custom_buttons=custom_buttons or [],
            # Добавляем данные для плейсхолдеров
            username=username,
            subscription_days=subscription_days_left,
            traffic_used_gb=traffic_used_gb,
            traffic_left_gb=traffic_left_gb,
            referral_count=referral_count,
            referral_earnings_kopeks=referral_earnings_kopeks,
            registration_days=registration_days,
            promo_group_id=promo_group_id,
            has_autopay=has_autopay,
        )

        keyboard = await MenuLayoutService.build_keyboard(db, context)
        giveaway_row = get_giveaway_menu_row()
        if giveaway_row:
            keyboard.inline_keyboard.append(giveaway_row)
        return keyboard

    # Fallback на синхронную версию
    return get_main_menu_keyboard(
        language=language,
        is_admin=is_admin,
        has_had_paid_subscription=has_had_paid_subscription,
        has_active_subscription=has_active_subscription,
        subscription_is_active=subscription_is_active,
        balance_kopeks=balance_kopeks,
        subscription=subscription,
        show_resume_checkout=show_resume_checkout,
        has_saved_cart=has_saved_cart,
        is_moderator=is_moderator,
        custom_buttons=custom_buttons,
    )


def get_giveaway_menu_row(use_premium_emoji: bool = False) -> Optional[List[InlineKeyboardButton]]:
    """Красная кнопка розыгрыша — пока он идёт, и только в основном бренде.

    Строится на каждом показе главного меню, поэтому любая ошибка (например,
    кривая дата в .env) прячет кнопку, а не ломает меню.
    """
    try:
        from app.services.giveaway_service import giveaway_service

        if current_brand().is_copycat or not giveaway_service.is_running():
            return None
    except Exception:
        logger.exception("Розыгрыш: не удалось решить, показывать ли кнопку")
        return None
    return [
        InlineKeyboardButton(
            text=_premium_button_label("🏆 РОЗЫГРЫШ X2 GTA VI", use_premium_emoji, "🏆"),
            callback_data="giveaway_menu",
            style=ButtonStyle.DANGER,
            icon_custom_emoji_id=(
                MAIN_MENU_CUSTOM_EMOJI_IDS["giveaway"] if use_premium_emoji else None
            ),
        )
    ]


def _get_localized_value(values, language: str, default_language: str = "en") -> str:
    if not isinstance(values, dict):
        return ""

    candidates = []
    normalized_language = (language or "").strip().lower()

    if normalized_language:
        candidates.append(normalized_language)
        if "-" in normalized_language:
            candidates.append(normalized_language.split("-")[0])

    default_language = (default_language or "").strip().lower()
    if default_language and default_language not in candidates:
        candidates.append(default_language)

    for candidate in candidates:
        if not candidate:
            continue
        value = values.get(candidate)
        if isinstance(value, str) and value.strip():
            return value

    for value in values.values():
        if isinstance(value, str) and value.strip():
            return value

    return ""


def _build_additional_buttons(additional_section, language: str) -> List[InlineKeyboardButton]:
    if not isinstance(additional_section, dict):
        return []

    buttons = additional_section.get("buttons")
    if not isinstance(buttons, list):
        return []

    localized_buttons: List[InlineKeyboardButton] = []

    for button in buttons:
        if not isinstance(button, dict):
            continue

        button_text = _get_localized_value(button.get("buttonText"), language)
        button_link = button.get("buttonLink")

        if not button_text or not button_link:
            continue

        localized_buttons.append(
            InlineKeyboardButton(text=button_text, url=button_link)
        )

    return localized_buttons


_LANGUAGE_DISPLAY_NAMES = {
    "ru": "🇷🇺 Русский",
    "ru-ru": "🇷🇺 Русский",
    "en": "🇬🇧 English",
    "en-us": "🇺🇸 English",
    "en-gb": "🇬🇧 English",
    "ua": "🇺🇦 Українська",
    "uk": "🇺🇦 Українська",
    "uk-ua": "🇺🇦 Українська",
    "kk": "🇰🇿 Қазақша",
    "kk-kz": "🇰🇿 Қазақша",
    "kz": "🇰🇿 Қазақша",
    "uz": "🇺🇿 Oʻzbekcha",
    "uz-uz": "🇺🇿 Oʻzbekcha",
    "tr": "🇹🇷 Türkçe",
    "tr-tr": "🇹🇷 Türkçe",
    "pl": "🇵🇱 Polski",
    "pl-pl": "🇵🇱 Polski",
    "de": "🇩🇪 Deutsch",
    "de-de": "🇩🇪 Deutsch",
    "fr": "🇫🇷 Français",
    "fr-fr": "🇫🇷 Français",
    "es": "🇪🇸 Español",
    "es-es": "🇪🇸 Español",
    "it": "🇮🇹 Italiano",
    "it-it": "🇮🇹 Italiano",
    "pt": "🇵🇹 Português",
    "pt-pt": "🇵🇹 Português",
    "pt-br": "🇧🇷 Português",
    "zh": "🇨🇳 中文",
    "zh-cn": "🇨🇳 中文 (简体)",
    "zh-hans": "🇨🇳 中文 (简体)",
    "zh-tw": "🇹🇼 中文 (繁體)",
    "zh-hant": "🇹🇼 中文 (繁體)",
    "vi": "🇻🇳 Tiếng Việt",
    "vi-vn": "🇻🇳 Tiếng Việt",
}

def get_rules_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=texts.RULES_ACCEPT, callback_data="rules_accept"),
            InlineKeyboardButton(text=texts.RULES_DECLINE, callback_data="rules_decline")
        ]
    ])

def get_privacy_policy_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.PRIVACY_POLICY_ACCEPT,
                callback_data="privacy_policy_accept"
            ),
            InlineKeyboardButton(
                text=texts.PRIVACY_POLICY_DECLINE,
                callback_data="privacy_policy_decline"
            )
        ]
    ])

def get_channel_sub_keyboard(
    channel_link: Optional[str],
    language: str = DEFAULT_LANGUAGE,
) -> InlineKeyboardMarkup:
    texts = get_texts(language)

    buttons: List[List[InlineKeyboardButton]] = []

    if channel_link:
        buttons.append(
            [
                InlineKeyboardButton(
                    text=texts.t("CHANNEL_SUBSCRIBE_BUTTON", "🔗 Подписаться"),
                    url=channel_link,
                )
            ]
        )

    buttons.append(
        [
            InlineKeyboardButton(
                text=texts.t("CHANNEL_CHECK_BUTTON", "✅ Я подписался"),
                callback_data="sub_channel_check",
            )
        ]
    )

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_post_registration_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.t("POST_REGISTRATION_TRIAL_BUTTON", "🚀 Подключиться бесплатно 🚀"),
                callback_data="trial_activate"
            )
        ],
        [InlineKeyboardButton(text=texts.t("SKIP_BUTTON", "Пропустить ➡️"), callback_data="back_to_menu")],
    ])


def get_language_selection_keyboard(
    current_language: Optional[str] = None,
    *,
    include_back: bool = False,
    language: str = DEFAULT_LANGUAGE,
) -> InlineKeyboardMarkup:
    available_languages = settings.get_available_languages()

    buttons: List[List[InlineKeyboardButton]] = []
    row: List[InlineKeyboardButton] = []

    normalized_current = (current_language or "").lower()

    for index, lang_code in enumerate(available_languages, start=1):
        normalized_code = lang_code.lower()
        display_name = _LANGUAGE_DISPLAY_NAMES.get(
            normalized_code,
            normalized_code.upper(),
        )

        prefix = "✅ " if normalized_code == normalized_current and normalized_current else ""

        row.append(
            InlineKeyboardButton(
                text=f"{prefix}{display_name}",
                callback_data=f"language_select:{normalized_code}",
            )
        )

        if len(row) == 2:
            buttons.append(row)
            row = []

    if row:
        buttons.append(row)

    if include_back:
        texts = get_texts(language)
        buttons.append([InlineKeyboardButton(text=texts.BACK, callback_data="back_to_menu")])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def _build_text_main_menu_keyboard(
    language: str,
    texts,
    *,
    is_admin: bool,
    is_moderator: bool,
) -> InlineKeyboardMarkup:
    profile_text = texts.t("MENU_PROFILE", "👤 Личный кабинет")
    miniapp_url = settings.get_main_menu_miniapp_url()

    if miniapp_url:
        profile_button = InlineKeyboardButton(
            text=profile_text,
            web_app=types.WebAppInfo(url=miniapp_url),
        )
    else:
        profile_button = InlineKeyboardButton(
            text=profile_text,
            callback_data="menu_profile_unavailable",
        )

    keyboard_rows: List[List[InlineKeyboardButton]] = [[profile_button]]

    if settings.is_language_selection_enabled():
        keyboard_rows.append([
            InlineKeyboardButton(text=texts.MENU_LANGUAGE, callback_data="menu_language")
        ])

    support_enabled = False
    try:
        from app.services.support_settings_service import SupportSettingsService

        support_enabled = SupportSettingsService.is_support_menu_enabled()
    except Exception:
        support_enabled = settings.SUPPORT_MENU_ENABLED

    if support_enabled:
        keyboard_rows.append([
            InlineKeyboardButton(text=texts.MENU_SUPPORT, callback_data="menu_support")
        ])

    if is_admin:
        keyboard_rows.append([
            InlineKeyboardButton(text=texts.MENU_ADMIN, callback_data="admin_panel")
        ])
    elif is_moderator:
        keyboard_rows.append([
            InlineKeyboardButton(text="🧑‍⚖️ Модерация", callback_data="moderator_panel")
        ])

    giveaway_row = get_giveaway_menu_row()
    if giveaway_row:
        keyboard_rows.append(giveaway_row)

    return InlineKeyboardMarkup(inline_keyboard=keyboard_rows)


def get_main_menu_keyboard(
    language: str = DEFAULT_LANGUAGE,
    is_admin: bool = False,
    has_had_paid_subscription: bool = False,
    has_active_subscription: bool = False,
    subscription_is_active: bool = False,
    balance_kopeks: int = 0,
    subscription=None,
    show_resume_checkout: bool = False,
    has_saved_cart: bool = False,  # Новый параметр для отображения уведомления о сохраненной корзине
    *,
    is_moderator: bool = False,
    custom_buttons: Optional[list[InlineKeyboardButton]] = None,
) -> InlineKeyboardMarkup:
    texts = get_texts(language)

    if settings.is_text_main_menu_mode():
        return _build_text_main_menu_keyboard(
            language,
            texts,
            is_admin=is_admin,
            is_moderator=is_moderator,
        )
    
    if settings.DEBUG:
        print(f"DEBUG KEYBOARD: language={language}, is_admin={is_admin}, has_had_paid={has_had_paid_subscription}, has_active={has_active_subscription}, sub_active={subscription_is_active}, balance={balance_kopeks}")
    
    safe_balance = balance_kopeks or 0
    if hasattr(texts, 'BALANCE_BUTTON') and safe_balance > 0:
        balance_button_text = texts.BALANCE_BUTTON.format(balance=texts.format_price(safe_balance))
    else:
        balance_button_text = texts.t(
            "BALANCE_BUTTON_DEFAULT",
            "💰 Баланс: {balance}",
        ).format(balance=texts.format_price(safe_balance))

    keyboard: list[list[InlineKeyboardButton]] = []
    paired_buttons: list[InlineKeyboardButton] = []

    if has_active_subscription and subscription_is_active:
        connect_mode = settings.CONNECT_BUTTON_MODE
        subscription_link = get_display_subscription_link(subscription)

        def _fallback_connect_button() -> InlineKeyboardButton:
            return InlineKeyboardButton(
                text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                callback_data="subscription_connect",
            )

        if connect_mode == "miniapp_subscription":
            if subscription_link:
                keyboard.append([
                    InlineKeyboardButton(
                        text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                        web_app=types.WebAppInfo(url=subscription_link)
                    )
                ])
            else:
                keyboard.append([_fallback_connect_button()])
        elif connect_mode == "miniapp_custom":
            keyboard.append([
                InlineKeyboardButton(
                    text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                    web_app=types.WebAppInfo(url=settings.MINIAPP_CUSTOM_URL)
                )
            ])
        elif connect_mode == "link":
            if subscription_link:
                keyboard.append([
                    InlineKeyboardButton(
                        text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                        url=subscription_link
                    )
                ])
            else:
                keyboard.append([_fallback_connect_button()])
        elif connect_mode == "happ_cryptolink":
            if subscription_link:
                keyboard.append([
                    InlineKeyboardButton(
                        text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                        callback_data="open_subscription_link",
                    )
                ])
            else:
                keyboard.append([_fallback_connect_button()])
        else:
            if subscription_link:
                from app.utils.subscription_utils import convert_subscription_link_to_happ_scheme
                redirect_link = get_happ_cryptolink_redirect_link(subscription_link)
                happ_scheme_link = convert_subscription_link_to_happ_scheme(subscription_link)
                connect_url = redirect_link or happ_scheme_link or subscription_link
                keyboard.append([
                    InlineKeyboardButton(
                        text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                        url=connect_url,
                    )
                ])
            else:
                keyboard.append([_fallback_connect_button()])

        happ_allowed = True
        if subscription is not None and getattr(subscription, "plan", None) is not None:
            happ_allowed = not getattr(subscription.plan, "custom_app_only", False)
        if happ_allowed:
            happ_row = get_happ_download_button_row(texts)
            if happ_row:
                keyboard.append(happ_row)
        keyboard.append([
            InlineKeyboardButton(text=texts.MENU_SUBSCRIPTION, callback_data="subscription")
        ])

        # Добавляем кнопку докупки трафика для лимитированных подписок
        if (
            settings.BUY_TRAFFIC_BUTTON_VISIBLE
            and subscription
            and not subscription.is_trial
            and (subscription.traffic_limit_gb or 0) > 0
        ):
            paired_buttons.append(
                InlineKeyboardButton(text=texts.t("BUY_TRAFFIC_BUTTON", "📈 Докупить трафик"), callback_data="buy_traffic")
            )

    keyboard.append([InlineKeyboardButton(text=balance_button_text, callback_data="menu_balance")])

    show_trial = not has_had_paid_subscription and not has_active_subscription

    show_buy = not has_active_subscription or not subscription_is_active
    current_subscription = subscription
    has_active_paid_subscription = bool(
        current_subscription
        and not getattr(current_subscription, "is_trial", False)
        and getattr(current_subscription, "is_active", False)
    )
    simple_purchase_button = None
    if settings.SIMPLE_SUBSCRIPTION_ENABLED:
        simple_purchase_button = InlineKeyboardButton(
            text=texts.MENU_SIMPLE_SUBSCRIPTION,
            callback_data="simple_subscription_purchase",
        )

    subscription_buttons: list[InlineKeyboardButton] = []

    if show_trial:
        subscription_buttons.append(
            InlineKeyboardButton(text=texts.MENU_TRIAL, callback_data="menu_trial")
        )

    if show_buy:
        subscription_buttons.append(
            InlineKeyboardButton(
                text=texts.t("MAIN_MENU_ACTIVATE_SUBSCRIPTION_BUTTON", "✅ Активировать подписку"),
                callback_data="sub_add_days",
            )
        )
    
    if subscription_buttons:
        paired_buttons.extend(subscription_buttons)
    if simple_purchase_button:
        paired_buttons.append(simple_purchase_button)

    if show_resume_checkout or has_saved_cart:
        resume_callback = (
            "return_to_saved_cart" if has_saved_cart else "subscription_resume_checkout"
        )
        paired_buttons.append(
            InlineKeyboardButton(
                text=texts.RETURN_TO_SUBSCRIPTION_CHECKOUT,
                callback_data=resume_callback,
            )
        )

    if custom_buttons:
        for button in custom_buttons:
            if isinstance(button, InlineKeyboardButton):
                paired_buttons.append(button)

    # Добавляем кнопки промокода и рефералов, учитывая настройки
    paired_buttons.append(
        InlineKeyboardButton(text=texts.MENU_PROMOCODE, callback_data="menu_promocode")
    )
    
    # Добавляем кнопку рефералов, только если программа включена
    if settings.is_referral_program_enabled():
        keyboard.append([
            InlineKeyboardButton(text=texts.MENU_REFERRALS, callback_data="menu_referrals")
        ])

    # Добавляем кнопку конкурсов
    if settings.CONTESTS_ENABLED and settings.CONTESTS_BUTTON_VISIBLE:
        paired_buttons.append(
            InlineKeyboardButton(text=texts.t("CONTESTS_BUTTON", "🎲 Конкурсы"), callback_data="contests_menu")
        )

    try:
        from app.services.support_settings_service import SupportSettingsService
        support_enabled = SupportSettingsService.is_support_menu_enabled()
    except Exception:
        support_enabled = settings.SUPPORT_MENU_ENABLED

    if support_enabled:
        paired_buttons.append(
            InlineKeyboardButton(text=texts.MENU_SUPPORT, callback_data="menu_support")
        )

    # Добавляем кнопку активации
    if settings.ACTIVATE_BUTTON_VISIBLE:
        paired_buttons.append(
            InlineKeyboardButton(text=settings.ACTIVATE_BUTTON_TEXT, callback_data="activate_button")
        )

    paired_buttons.append(
        InlineKeyboardButton(
            text=texts.t("MENU_INFO", "ℹ️ Инфо"),
            callback_data="menu_info",
        )
    )

    if settings.is_language_selection_enabled():
        paired_buttons.append(
            InlineKeyboardButton(text=texts.MENU_LANGUAGE, callback_data="menu_language")
        )

    for i in range(0, len(paired_buttons), 2):
        row = paired_buttons[i : i + 2]
        keyboard.append(row)

    if settings.DEBUG:
        print(f"DEBUG KEYBOARD: is_admin={is_admin}, добавляем админ кнопку: {is_admin}")

    if is_admin:
        if settings.DEBUG:
            print("DEBUG KEYBOARD: Админ кнопка ДОБАВЛЕНА!")
        keyboard.append([
            InlineKeyboardButton(text=texts.MENU_ADMIN, callback_data="admin_panel")
        ])
    else:
        if settings.DEBUG:
            print("DEBUG KEYBOARD: Админ кнопка НЕ добавлена")
    # Moderator access (limited support panel)
    if (not is_admin) and is_moderator:
        keyboard.append([
            InlineKeyboardButton(text="🧑‍⚖️ Модерация", callback_data="moderator_panel")
        ])

    giveaway_row = get_giveaway_menu_row()
    if giveaway_row:
        keyboard.append(giveaway_row)

    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_info_menu_keyboard(
    language: str = DEFAULT_LANGUAGE,
    show_privacy_policy: bool = False,
    show_public_offer: bool = False,
    show_faq: bool = False,
    show_promo_groups: bool = False,
) -> InlineKeyboardMarkup:
    texts = get_texts(language)

    buttons: List[List[InlineKeyboardButton]] = []

    if show_faq:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("MENU_FAQ", "❓ FAQ"),
                callback_data="menu_faq",
            )
        ])

    if show_promo_groups:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("MENU_PROMO_GROUPS_INFO", "🎯 Промогруппы"),
                callback_data="menu_info_promo_groups",
            )
        ])

    brand = current_brand()

    if show_privacy_policy and brand.privacy_url:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("MENU_PRIVACY_POLICY", "🛡️ Политика конф."),
                url=brand.privacy_url,
            )
        ])

    if show_public_offer:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("MENU_PUBLIC_OFFER", "📄 Оферта"),
                callback_data="menu_public_offer",
            )
        ])

    if brand.terms_url:
        buttons.append([
            InlineKeyboardButton(
                text=texts.MENU_RULES,
                url=brand.terms_url,
            )
        ])

    server_status_mode = settings.get_server_status_mode()
    server_status_text = texts.t("MENU_SERVER_STATUS", "📊 Статус серверов")

    if server_status_mode == "external_link":
        status_url = settings.get_server_status_external_url()
        if status_url:
            buttons.append([InlineKeyboardButton(text=server_status_text, url=status_url)])
    elif server_status_mode == "external_link_miniapp":
        status_url = settings.get_server_status_external_url()
        if status_url:
            buttons.append([
                InlineKeyboardButton(
                    text=server_status_text,
                    web_app=types.WebAppInfo(url=status_url),
                )
            ])
    elif server_status_mode == "xray":
        buttons.append([
            InlineKeyboardButton(
                text=server_status_text,
                callback_data="menu_server_status",
            )
        ])

    buttons.append([InlineKeyboardButton(text=texts.BACK, callback_data="back_to_menu")])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_happ_download_button_row(texts) -> Optional[List[InlineKeyboardButton]]:
    if not settings.is_happ_download_button_enabled():
        return None

    return [
        InlineKeyboardButton(
            text=texts.t("HAPP_DOWNLOAD_BUTTON", "⬇️ Скачать Happ"),
            callback_data="subscription_happ_download"
        )
    ]


def get_happ_cryptolink_keyboard(
    subscription_link: str,
    language: str = DEFAULT_LANGUAGE,
    redirect_link: Optional[str] = None,
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    final_redirect_link = redirect_link or get_happ_cryptolink_redirect_link(subscription_link)

    buttons: List[List[InlineKeyboardButton]] = []

    if final_redirect_link:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                url=final_redirect_link,
            )
        ])

    buttons.extend([
        [
            InlineKeyboardButton(
                text=texts.t("HAPP_PLATFORM_IOS", "🍎 iOS"),
                callback_data="happ_download_ios",
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("HAPP_PLATFORM_ANDROID", "🤖 Android"),
                callback_data="happ_download_android",
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("HAPP_PLATFORM_MACOS", "🖥️ Mac OS"),
                callback_data="happ_download_macos",
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("HAPP_PLATFORM_WINDOWS", "💻 Windows"),
                callback_data="happ_download_windows",
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("BACK_TO_MAIN_MENU_BUTTON", "⬅️ В главное меню"),
                callback_data="back_to_menu",
            )
        ],
    ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_happ_download_platform_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    buttons = [
        [InlineKeyboardButton(text=texts.t("HAPP_PLATFORM_IOS", "🍎 iOS"), callback_data="happ_download_ios")],
        [InlineKeyboardButton(text=texts.t("HAPP_PLATFORM_ANDROID", "🤖 Android"), callback_data="happ_download_android")],
        [InlineKeyboardButton(text=texts.t("HAPP_PLATFORM_MACOS", "🖥️ Mac OS"), callback_data="happ_download_macos")],
        [InlineKeyboardButton(text=texts.t("HAPP_PLATFORM_WINDOWS", "💻 Windows"), callback_data="happ_download_windows")],
        [InlineKeyboardButton(text=texts.BACK, callback_data="happ_download_close")],
    ]

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_happ_download_link_keyboard(language: str, link: str) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    buttons = [
        [InlineKeyboardButton(text=texts.t("HAPP_DOWNLOAD_OPEN_LINK", "🔗 Открыть ссылку"), url=link)],
        [InlineKeyboardButton(text=texts.BACK, callback_data="happ_download_back")],
    ]

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_back_keyboard(
    language: str = DEFAULT_LANGUAGE,
    callback_data: str = "back_to_menu",
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=texts.BACK, callback_data=callback_data)]
    ])


def get_server_status_keyboard(
    language: str,
    current_page: int,
    total_pages: int,
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard: list[list[InlineKeyboardButton]] = [
        [
            InlineKeyboardButton(
                text=texts.t("SERVER_STATUS_REFRESH", "🔄 Обновить"),
                callback_data=f"server_status_page:{current_page}",
            )
        ]
    ]

    if total_pages > 1:
        nav_row: list[InlineKeyboardButton] = []

        if current_page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text=texts.t("SERVER_STATUS_PREV_PAGE", "⬅️ Назад"),
                    callback_data=f"server_status_page:{current_page - 1}",
                )
            )

        if current_page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text=texts.t("SERVER_STATUS_NEXT_PAGE", "Вперед ➡️"),
                    callback_data=f"server_status_page:{current_page + 1}",
                )
            )

        if nav_row:
            keyboard.append(nav_row)

    keyboard.append([InlineKeyboardButton(text=texts.BACK, callback_data="back_to_menu")])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_insufficient_balance_keyboard(
    language: str = DEFAULT_LANGUAGE,
    resume_callback: str | None = None,
    amount_kopeks: int | None = None,
    has_saved_cart: bool = False,  # Новый параметр для указания наличия сохраненной корзины
) -> InlineKeyboardMarkup:

    texts = get_texts(language)
    keyboard = get_payment_methods_keyboard(amount_kopeks or 0, language)

    back_row_index: int | None = None

    if keyboard.inline_keyboard:
        last_row = keyboard.inline_keyboard[-1]
        if (
            len(last_row) == 1
            and isinstance(last_row[0], InlineKeyboardButton)
            and last_row[0].callback_data in {"menu_balance", "back_to_menu"}
        ):
            keyboard.inline_keyboard[-1][0] = InlineKeyboardButton(
                text=texts.t("PAYMENT_RETURN_HOME_BUTTON", "🏠 На главную"),
                callback_data="back_to_menu",
            )
            back_row_index = len(keyboard.inline_keyboard) - 1

    # Если есть сохраненная корзина, добавляем кнопку возврата к оформлению
    if has_saved_cart:
        return_row = [
            InlineKeyboardButton(
                text=texts.RETURN_TO_SUBSCRIPTION_CHECKOUT,
                callback_data="return_to_saved_cart",
            )
        ]
        insert_index = back_row_index if back_row_index is not None else len(keyboard.inline_keyboard)
        keyboard.inline_keyboard.insert(insert_index, return_row)
    elif resume_callback:
        return_row = [
            InlineKeyboardButton(
                text=texts.RETURN_TO_SUBSCRIPTION_CHECKOUT,
                callback_data=resume_callback,
            )
        ]
        insert_index = back_row_index if back_row_index is not None else len(keyboard.inline_keyboard)
        keyboard.inline_keyboard.insert(insert_index, return_row)

    return keyboard


def get_subscription_keyboard(
    language: str = DEFAULT_LANGUAGE,
    has_subscription: bool = False,
    is_trial: bool = False,
    subscription=None,
    subscription_is_expired: bool = False,
    plan_custom_app_only: bool = False,
) -> InlineKeyboardMarkup:
    from app.config import settings

    texts = get_texts(language)
    keyboard = []
    has_direct_payment_methods = False

    is_tiered_subscription = (
        has_subscription
        and not subscription_is_expired
        and subscription is not None
        and getattr(subscription, "plan_id", None) is not None
    )

    if subscription_is_expired or not has_subscription:
        # Expired or no subscription — route to new tariffs page
        keyboard.append([
            build_miniapp_or_callback_button(
                text=texts.t("MENU_SUBSCRIPTION_INACTIVE", "🎟 Активировать подписку"),
                callback_data="subscription_tariffs",
            )
        ])
    elif has_subscription:
        subscription_link = get_display_subscription_link(subscription) if subscription else None
        if subscription_link:
            connect_mode = settings.CONNECT_BUTTON_MODE

            if connect_mode == "miniapp_subscription":
                keyboard.append([
                    InlineKeyboardButton(
                        text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                        web_app=types.WebAppInfo(url=subscription_link)
                    )
                ])
            elif connect_mode == "miniapp_custom":
                if settings.MINIAPP_CUSTOM_URL:
                    keyboard.append([
                        InlineKeyboardButton(
                            text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                            web_app=types.WebAppInfo(url=settings.MINIAPP_CUSTOM_URL)
                        )
                    ])
                else:
                    keyboard.append([
                        InlineKeyboardButton(text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"), callback_data="subscription_connect")
                    ])
            elif connect_mode == "link":
                keyboard.append([
                    InlineKeyboardButton(text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"), url=subscription_link)
                ])
            elif connect_mode == "happ_cryptolink":
                keyboard.append([
                    InlineKeyboardButton(
                        text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                        callback_data="open_subscription_link",
                    )
                ])
            else:
                keyboard.append([
                    InlineKeyboardButton(text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"), callback_data="subscription_connect")
                ])
        elif settings.CONNECT_BUTTON_MODE == "miniapp_custom":
            keyboard.append([
                InlineKeyboardButton(
                    text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                    web_app=types.WebAppInfo(url=settings.MINIAPP_CUSTOM_URL)
                )
            ])
        else:
            keyboard.append([
                InlineKeyboardButton(text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"), callback_data="subscription_connect")
            ])

        if not plan_custom_app_only:
            happ_row = get_happ_download_button_row(texts)
            if happ_row:
                keyboard.append(happ_row)

        if is_tiered_subscription:
            # New-tier layout: Renew, Tariffs, Settings, Autopay (bottom)
            keyboard.append([
                InlineKeyboardButton(
                    text=texts.t("SUBSCRIPTION_RENEW_BUTTON", "💎 Продлить"),
                    callback_data="subscription_renew_current",
                )
            ])
            keyboard.append([
                InlineKeyboardButton(
                    text=texts.t("SUBSCRIPTION_TARIFFS_BUTTON", "📋 Тарифы"),
                    callback_data="subscription_tariffs",
                )
            ])
            keyboard.append([
                InlineKeyboardButton(
                    text=texts.t("SUBSCRIPTION_SETTINGS_BUTTON", "⚙️ Настройки подписки"),
                    callback_data="subscription_settings",
                )
            ])
            keyboard.append([
                InlineKeyboardButton(
                    text=texts.t("AUTOPAY_BUTTON", "💳 Автоплатеж"),
                    callback_data="subscription_autopay",
                )
            ])
        else:
            # Legacy layout: keep current order (Extend, Autopay, then Buy/Settings)
            if not is_trial:
                keyboard.append([
                    build_miniapp_or_callback_button(text=texts.MENU_EXTEND_SUBSCRIPTION, callback_data="subscription_extend")
                ])
                keyboard.append([
                    InlineKeyboardButton(
                        text=texts.t("AUTOPAY_BUTTON", "💳 Автоплатеж"),
                        callback_data="subscription_autopay",
                    )
                ])

            if is_trial:
                keyboard.append([
                    InlineKeyboardButton(text=texts.MENU_BUY_SUBSCRIPTION, callback_data="subscription_upgrade")
                ])
            else:
                keyboard.append([
                    InlineKeyboardButton(
                        text=texts.t("SUBSCRIPTION_SETTINGS_BUTTON", "⚙️ Настройки подписки"),
                        callback_data="subscription_settings",
                    )
                ])
                # Optional migration entry: lets legacy users see the new tiered plans
                keyboard.append([
                    InlineKeyboardButton(
                        text=texts.t("SUBSCRIPTION_TARIFFS_LEGACY_BUTTON", "📋 Перейти на новые тарифы"),
                        callback_data="subscription_tariffs",
                    )
                ])

    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="back_to_menu")
    ])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def _format_kopeks_short(amount_kopeks: int) -> str:
    """₽-formatted price for keyboard labels (rounded to whole rubles)."""
    rubles = int(round(amount_kopeks / 100))
    return f"{rubles}₽"


_TARIFF_PERIOD_LABEL_KEYS = {
    30: "TARIFF_PERIOD_BUTTON_1M",
    90: "TARIFF_PERIOD_BUTTON_3M",
    180: "TARIFF_PERIOD_BUTTON_6M",
    360: "TARIFF_PERIOD_BUTTON_1Y",
    720: "TARIFF_PERIOD_BUTTON_2Y",
}
_TARIFF_PERIOD_LABEL_FALLBACKS = {
    30: "1 мес — {price}",
    90: "3 мес — {price}",
    180: "6 мес — {price}",
    360: "1 год — {price}",
    720: "2 года — {price}",
}


def _tariff_period_button_label(
    period_days: int,
    price_kopeks: int,
    texts,
) -> str:
    """Period button label. For periods > 30 days appends the per-month price, e.g.
    "3 мес — 600₽ · (200₽/мес)"."""
    base = texts.t(
        _TARIFF_PERIOD_LABEL_KEYS[period_days],
        _TARIFF_PERIOD_LABEL_FALLBACKS[period_days],
    ).format(price=_format_kopeks_short(price_kopeks))

    if period_days <= 30:
        return base

    months = period_days / 30
    per_month = int(round(price_kopeks / months))
    return texts.t(
        "TARIFF_PERIOD_PERMONTH_SUFFIX", "{base} · ({per_month}/мес)"
    ).format(base=base, per_month=_format_kopeks_short(per_month))


def _tariff_period_rows(
    period_prices: dict,
    texts,
    callback_prefix: str,
    sale_discounts: Optional[dict] = None,
    gift_period_days: Optional[int] = None,
) -> List[List[InlineKeyboardButton]]:
    """Period buttons in display order; the hit period is first and highlighted.

    Хит и свой порядок — только у основного бота; витрины как было.
    `sale_discounts` — {period_days: percent} акции: такие кнопки получают «🔥».
    `gift_period_days` — период с подарком Кибер-понедельника: кнопка «3+3 мес 🎁»,
    а кнопки «6 мес» в этот день нет.
    """
    promo = not current_brand().is_copycat
    sale_discounts = sale_discounts or {}
    rows: List[List[InlineKeyboardButton]] = []
    for period_days in _TARIFF_PERIOD_ORDER if promo else _TARIFF_PERIOD_PLAIN_ORDER:
        price_kopeks = period_prices.get(period_days)
        if price_kopeks is None:
            continue
        if gift_period_days and period_days == 180:
            continue
        is_hit = promo and period_days == _TARIFF_HIT_PERIOD_DAYS
        if gift_period_days and period_days == gift_period_days:
            label = texts.t("TARIFF_PERIOD_GIFT_LABEL", "3+3 мес 🎁 — {price}").format(
                price=_format_kopeks_short(price_kopeks)
            )
        else:
            label = _tariff_period_button_label(period_days, price_kopeks, texts)
            if is_hit:
                label = texts.t("TARIFF_PERIOD_HIT_SUFFIX", "{base} · ⭐️ хит").format(base=label)
        sale_percent = sale_discounts.get(period_days)
        if sale_percent:
            # Процент скидки — в шапке экрана: на кнопке он не влезает на телефоне.
            label = texts.t("TARIFF_PERIOD_SALE_LABEL", "🔥 {base}").format(base=label)
        rows.append([
            InlineKeyboardButton(
                text=label,
                callback_data=f"{callback_prefix}:{period_days}",
                style=ButtonStyle.SUCCESS if is_hit else None,
            )
        ])
    return rows


# Порядок кнопок тарифов: хит первым, остальные — как в БД (по sort_order).
_TARIFF_BUTTON_ORDER = ("plus", "pro", "solo")
_TARIFF_HIT_CODE = "plus"
# Solo со страницы тарифов сначала предлагает взять Plus (экран tariff_solo_upsell).
_SOLO_UPSELL_CODE = "solo"
_SOLO_UPSELL_CALLBACK = "tariff_solo_upsell"
# Хит среди периодов идёт первым и подсвечен; дальше — по возрастанию.
_TARIFF_PERIOD_ORDER = (90, 30, 360, 720)
_TARIFF_PERIOD_PLAIN_ORDER = (30, 90, 360, 720)
_TARIFF_HIT_PERIOD_DAYS = 90


def _tariff_button_rank(plan) -> int:
    code = (getattr(plan, "code", "") or "").lower()
    if code in _TARIFF_BUTTON_ORDER:
        return _TARIFF_BUTTON_ORDER.index(code)
    return len(_TARIFF_BUTTON_ORDER)


def get_tariffs_keyboard(
    plans_with_lowest_monthly: List[tuple],
    language: str = DEFAULT_LANGUAGE,
    current_plan_id: Optional[int] = None,
    current_plan_label: Optional[str] = None,
    back_callback: str = "subscription",
) -> InlineKeyboardMarkup:
    """One row per tariff card; `plans_with_lowest_monthly` is [(plan, lowest_monthly_kopeks), ...]."""
    texts = get_texts(language)
    rows: List[List[InlineKeyboardButton]] = []

    # Хит и свой порядок — только у основного бота; витрины как было.
    promo = not current_brand().is_copycat
    ordered = (
        sorted(plans_with_lowest_monthly, key=lambda item: _tariff_button_rank(item[0]))
        if promo
        else plans_with_lowest_monthly
    )
    has_hit_plan = any(
        (getattr(plan, "code", "") or "").lower() == _TARIFF_HIT_CODE for plan, _ in ordered
    )
    for plan, lowest_monthly in ordered:
        code = (getattr(plan, "code", "") or "").lower()
        is_hit = promo and code == _TARIFF_HIT_CODE
        # Апселл только при покупке с нуля: с активной подпиской Solo ведёт
        # на продление или смену тарифа, а не на выбор периода.
        callback_data = (
            _SOLO_UPSELL_CALLBACK
            if promo and has_hit_plan and current_plan_id is None and code == _SOLO_UPSELL_CODE
            else f"tariff_select:{plan.code}"
        )
        if current_plan_id is not None and plan.id == current_plan_id and current_plan_label:
            label = current_plan_label
        elif is_hit:
            label = texts.t(
                "TARIFF_BUTTON_SELECT_HIT",
                "Выбрать {name} · ⭐️ хит",
            ).format(name=plan.display_name)
        else:
            label = texts.t(
                "TARIFF_BUTTON_SELECT",
                "Выбрать {name}",
            ).format(name=plan.display_name)
        rows.append([
            InlineKeyboardButton(
                text=label,
                callback_data=callback_data,
                style=ButtonStyle.SUCCESS if is_hit else None,
            )
        ])

    rows.append([
        InlineKeyboardButton(
            text=texts.t("TARIFFS_BACK", "⬅️ Назад"),
            callback_data=back_callback,
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_solo_upsell_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    """Plus выше Solo: экран апселла перед выбором периода Solo."""
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text=texts.t("TARIFF_SOLO_UPSELL_PLUS", "Выбрать Plus"),
            callback_data=f"tariff_select:{_TARIFF_HIT_CODE}",
            style=ButtonStyle.SUCCESS,
        )],
        [InlineKeyboardButton(
            text=texts.t("TARIFF_SOLO_UPSELL_SOLO", "Выбрать Solo"),
            callback_data=f"tariff_select:{_SOLO_UPSELL_CODE}",
        )],
        [InlineKeyboardButton(
            text=texts.t("TARIFFS_BACK", "⬅️ Назад"),
            callback_data="subscription_tariffs",
        )],
    ])


def get_tariff_periods_keyboard(
    plan_code: str,
    period_prices: dict,
    language: str = DEFAULT_LANGUAGE,
    sale_discounts: Optional[dict] = None,
    gift_period_days: Optional[int] = None,
) -> InlineKeyboardMarkup:
    """`period_prices` is {period_days: price_kopeks}."""
    texts = get_texts(language)
    rows = _tariff_period_rows(
        period_prices, texts, f"tariff_buy:{plan_code}", sale_discounts, gift_period_days
    )

    rows.append([
        InlineKeyboardButton(
            text=texts.t("TARIFFS_BACK", "⬅️ Назад"),
            callback_data="subscription_tariffs",
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_tariff_upgrade_keyboard(
    plan_code: str,
    delta_kopeks: int,
    plan_display_name: str,
    language: str = DEFAULT_LANGUAGE,
) -> InlineKeyboardMarkup:
    """Single confirm button + back. The delta is prorated to remaining days."""
    texts = get_texts(language)
    if delta_kopeks <= 0:
        label = texts.t(
            "TARIFF_UPGRADE_FREE_BUTTON",
            "Перейти на {name} (бесплатно)",
        ).format(name=plan_display_name)
    else:
        label = texts.t(
            "TARIFF_UPGRADE_BUTTON",
            "Доплатить {delta} → {name}",
        ).format(delta=_format_kopeks_short(delta_kopeks), name=plan_display_name)

    rows = [
        [
            InlineKeyboardButton(
                text=label,
                callback_data=f"tariff_upgrade_confirm:{plan_code}",
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("TARIFFS_BACK", "⬅️ Назад"),
                callback_data="subscription_tariffs",
            )
        ],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_renew_periods_keyboard(
    plan_id: int,
    period_prices: dict,
    language: str = DEFAULT_LANGUAGE,
    sale_discounts: Optional[dict] = None,
    gift_period_days: Optional[int] = None,
) -> InlineKeyboardMarkup:
    """Renew at the current tier; one row per available period."""
    texts = get_texts(language)
    rows = _tariff_period_rows(
        period_prices, texts, f"tariff_renew:{plan_id}", sale_discounts, gift_period_days
    )

    rows.append([
        InlineKeyboardButton(
            text=texts.t("TARIFFS_BACK", "⬅️ Назад"),
            callback_data="subscription",
        )
    ])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_payment_methods_keyboard_with_cart(
    language: str = "ru",
    amount_kopeks: int = 0,
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = get_payment_methods_keyboard(amount_kopeks, language)
    
    # Добавляем кнопку "Очистить корзину"
    keyboard.inline_keyboard.append([
        InlineKeyboardButton(
            text="🗑️ Очистить корзину и вернуться",
            callback_data="clear_saved_cart"
        )
    ])
    
    # Добавляем кнопку возврата к оформлению подписки
    keyboard.inline_keyboard.insert(-1, [  # Вставляем перед кнопкой "назад"
        InlineKeyboardButton(
            text=texts.RETURN_TO_SUBSCRIPTION_CHECKOUT,
            callback_data="return_to_saved_cart"
        )
    ])
    
    return keyboard

def get_subscription_confirm_keyboard_with_cart(language: str = "ru") -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(
            text="✅ Подтвердить покупку",
            callback_data="subscription_confirm"
        )],
        [InlineKeyboardButton(
            text="🗑️ Очистить корзину",
            callback_data="clear_saved_cart"
        )],
        [InlineKeyboardButton(
            text=texts.BACK,
            callback_data="subscription_config_back"  # Изменили на возврат к настройке
        )]
    ])

def get_insufficient_balance_keyboard_with_cart(
    language: str = "ru",
    amount_kopeks: int = 0,
) -> InlineKeyboardMarkup:
    # Используем обновленную версию с флагом has_saved_cart=True
    keyboard = get_insufficient_balance_keyboard(
        language,
        amount_kopeks=amount_kopeks,
        has_saved_cart=True,
    )

    # Добавляем кнопку очистки корзины в начало
    keyboard.inline_keyboard.insert(
        0,
        [
            InlineKeyboardButton(
                text="🗑️ Очистить корзину и вернуться",
                callback_data="clear_saved_cart",
            )
        ],
    )

    return keyboard

def get_trial_keyboard(language: str = "ru") -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=texts.t("TRIAL_ACTIVATE_BUTTON", "🎁 Активировать"), callback_data="trial_activate"),
            InlineKeyboardButton(text=texts.BACK, callback_data="back_to_menu")
        ]
    ])


def get_subscription_period_keyboard(
    language: str = DEFAULT_LANGUAGE,
    user: Optional[User] = None
) -> InlineKeyboardMarkup:
    """
    Generate subscription period selection keyboard with personalized pricing.

    Args:
        language: User's language code
        user: User object for personalized discounts (None = default discounts)

    Returns:
        InlineKeyboardMarkup with period buttons showing personalized prices
    """
    from app.utils.price_display import calculate_user_price

    texts = get_texts(language)
    keyboard = []

    available_periods = settings.get_available_subscription_periods()

    for days in available_periods:
        # Get base price for this period
        base_price = PERIOD_PRICES.get(days, 0)

        # Calculate personalized price with user's discounts
        price_info = calculate_user_price(user, base_price, days, "period")

        # Format period description
        period_display = format_period_description(days, language)

        # Format button text with discount display
        button_text = format_price_button(
            period_label=period_display,
            price_info=price_info,
            format_price_func=texts.format_price,
            emphasize=False,
            add_exclamation=False
        )

        keyboard.append([
            InlineKeyboardButton(
                text=button_text,
                callback_data=f"period_{days}"
            )
        ])

    # Кнопка "Простая покупка" была убрана из выбора периода подписки

    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="back_to_menu")
    ])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_traffic_packages_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    import logging
    logger = logging.getLogger(__name__)
    
    from app.config import settings
    
    if settings.is_traffic_fixed():
        return get_back_keyboard(language)
    
    logger.info(f"🔍 RAW CONFIG: '{settings.TRAFFIC_PACKAGES_CONFIG}'")
    
    all_packages = settings.get_traffic_packages()
    logger.info(f"🔍 ALL PACKAGES: {all_packages}")
    
    enabled_packages = [pkg for pkg in all_packages if pkg['enabled']]
    disabled_packages = [pkg for pkg in all_packages if not pkg['enabled']]
    
    logger.info(f"🔍 ENABLED: {len(enabled_packages)} packages")
    logger.info(f"🔍 DISABLED: {len(disabled_packages)} packages")
    
    for pkg in disabled_packages:
        logger.info(f"🔍 DISABLED PACKAGE: {pkg['gb']}GB = {pkg['price']} kopeks, enabled={pkg['enabled']}")
    
    texts = get_texts(language)
    keyboard = []
    
    traffic_packages = settings.get_traffic_packages()
    
    for package in traffic_packages:
        gb = package["gb"]
        price = package["price"]  
        enabled = package["enabled"]
        
        if not enabled:
            continue
        
        if gb == 0:
            text = f"♾️ Безлимит - {settings.format_price(package['price'])}"
        else:
            text = f"📊 {gb} ГБ - {settings.format_price(package['price'])}"
        
        keyboard.append([
            InlineKeyboardButton(text=text, callback_data=f"traffic_{gb}")
        ])

    if not keyboard:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("TRAFFIC_PACKAGES_NOT_CONFIGURED", "⚠️ Пакеты трафика не настроены"), 
                callback_data="no_traffic_packages"
            )
        ])
    
    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="subscription_config_back")
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_countries_keyboard(countries: List[dict], selected: List[str], language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = []
    
    for country in countries:
        if not country.get('is_available', True):
            continue 
            
        emoji = "✅" if country['uuid'] in selected else "⚪"
        
        if country['price_kopeks'] > 0:
            price_text = f" (+{texts.format_price(country['price_kopeks'])})"
        else:
            price_text = " (Бесплатно)"
        
        keyboard.append([
            InlineKeyboardButton(
                text=f"{emoji} {country['name']}{price_text}",
                callback_data=f"country_{country['uuid']}"
            )
        ])
    
    if not keyboard:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("NO_SERVERS_AVAILABLE", "❌ Нет доступных серверов"),
                callback_data="no_servers"
            )
        ])
    
    keyboard.extend([
        [InlineKeyboardButton(text=texts.t("CONTINUE_BUTTON", "✅ Продолжить"), callback_data="countries_continue")],
        [InlineKeyboardButton(text=texts.BACK, callback_data="subscription_config_back")]
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_devices_keyboard(
    current: int,
    language: str = DEFAULT_LANGUAGE,
    period_days: int = 30,
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = []
    
    start_devices = settings.DEFAULT_DEVICE_LIMIT
    max_devices = settings.MAX_DEVICES_LIMIT if settings.MAX_DEVICES_LIMIT > 0 else 50
    end_devices = min(max_devices + 1, start_devices + 10)
    
    buttons = []
    
    for devices in range(start_devices, end_devices): 
        additional_devices = max(0, devices - settings.DEFAULT_DEVICE_LIMIT)
        # Calculate proportional price: (additional * price * days) / 30
        price = int((additional_devices * settings.PRICE_PER_DEVICE * period_days) / 30)
        
        price_text = f" (+{texts.format_price(price)})" if price > 0 else " (вкл.)"
        emoji = "✅" if devices == current else "⚪"
        
        button_text = f"{emoji} {devices}{price_text}"
        
        buttons.append(
            InlineKeyboardButton(
                text=button_text,
                callback_data=f"devices_{devices}"
            )
        )
    
    for i in range(0, len(buttons), 2):
        if i + 1 < len(buttons):
            keyboard.append([buttons[i], buttons[i + 1]])
        else:
            keyboard.append([buttons[i]])
    
    keyboard.extend([
        [InlineKeyboardButton(text=texts.t("CONTINUE_BUTTON", "✅ Продолжить"), callback_data="devices_continue")],
        [InlineKeyboardButton(text=texts.BACK, callback_data="subscription_config_back")]
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def _get_device_declension(count: int) -> str:
    if count % 10 == 1 and count % 100 != 11:
        return "устройство"
    elif count % 10 in [2, 3, 4] and count % 100 not in [12, 13, 14]:
        return "устройства"
    else:
        return "устройств"

def get_subscription_confirm_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=texts.CONFIRM, callback_data="subscription_confirm"),
            InlineKeyboardButton(text=texts.CANCEL, callback_data="subscription_cancel")
        ]
    ])


def get_balance_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    
    keyboard = [
        [
            InlineKeyboardButton(text=texts.BALANCE_HISTORY, callback_data="balance_history"),
            InlineKeyboardButton(text=texts.BALANCE_TOP_UP, callback_data="balance_topup")
        ],
        [
            InlineKeyboardButton(text=texts.BACK, callback_data="back_to_menu")
        ]
    ]
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def _auto_route_available(amount_kopeks: int, source: str) -> bool:
    """Доступна ли единая кнопка «Оплатить» для этой суммы и поверхности.

    Импорт внутри функции: inline.py подтягивается очень рано, а роутер тянет
    за собой модели и сервисы — на уровне модуля это дало бы цикл.
    """
    try:
        from app.services.payment_gateway_router import payment_gateway_router

        if not payment_gateway_router.is_enabled(source):
            return False
        return bool(
            payment_gateway_router.eligible_gateways(int(amount_kopeks or 0), source=source)
        )
    except Exception:  # pragma: no cover - клавиатура не должна падать
        return False


def _build_auto_pay_button(
    amount_kopeks: int,
    language: str,
    callback_data: str,
) -> InlineKeyboardButton:
    texts = get_texts(language)
    return InlineKeyboardButton(
        text=texts.t("PAYMENT_AUTO_PAY_BUTTON", "\U0001f4b3 Оплатить {amount}").format(
            amount=settings.format_price(int(amount_kopeks or 0))
        ),
        callback_data=callback_data,
    )


def get_balance_topup_payment_methods_keyboard(
    amount_kopeks: int,
    language: str = DEFAULT_LANGUAGE,
    username: Optional[str] = None,
) -> InlineKeyboardMarkup:
    """Payment options reserved for direct balance top-ups."""

    texts = get_texts(language)
    amount_kopeks = max(0, int(amount_kopeks or 0))

    def _build_callback(method: str) -> str:
        return f"topup_amount|{method}|{amount_kopeks}"

    keyboard: list[list[InlineKeyboardButton]] = []
    if settings.is_platega_enabled() and can_use_platega_subscription(username):
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=texts.t(
                        "PLATEGA_SUBSCRIPTION_BUTTON",
                        "🕑 СБП — регулярно (раз в месяц)",
                    ),
                    callback_data=_build_callback("platega_subscription"),
                )
            ]
        )

    # Единая кнопка: шлюз выбирается роутером в момент формирования счёта.
    # Регулярный СБП выше — это другой продукт, а не карточный шлюз.
    if _auto_route_available(amount_kopeks, "balance_topup"):
        keyboard.append(
            [_build_auto_pay_button(amount_kopeks, language, _build_callback("auto"))]
        )
    elif settings.is_platega_universal_enabled():
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=texts.t(
                        "PLATEGA_ONE_TIME_BUTTON",
                        "💳 СБП/Карта/Крипто — разово",
                    ),
                    callback_data=_build_callback("platega_universal"),
                )
            ]
        )

    if not keyboard:
        keyboard.append(
            [
                InlineKeyboardButton(
                    text=texts.t(
                        "PAYMENTS_TEMPORARILY_UNAVAILABLE",
                        "⚠️ Способы оплаты временно недоступны",
                    ),
                    callback_data="payment_methods_unavailable",
                )
            ]
        )

    keyboard.append(
        [
            InlineKeyboardButton(
                text=texts.BACK,
                callback_data="balance_topup_reset" if amount_kopeks else "back_to_menu",
            )
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


# Поверхность роутера → метод в callback единой кнопки «Оплатить».
# handle_topup_amount_callback маппит метод обратно в SOURCE_* — так роутер
# при выставлении счёта знает ту же поверхность, по которой кнопка показана.
_AUTO_METHOD_BY_SOURCE = {
    "balance_topup": "auto",
    "subscription_cart": "auto_cart",
    "tariff_partial": "auto_partial",
}


def get_payment_methods_keyboard(
    amount_kopeks: int,
    language: str = DEFAULT_LANGUAGE,
    *,
    include_tribute: bool = True,
    router_source: str = "subscription_cart",
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = []
    has_direct_payment_methods = False

    amount_kopeks = max(0, int(amount_kopeks or 0))

    def _build_callback(method: str) -> str:
        if amount_kopeks > 0:
            return f"topup_amount|{method}|{amount_kopeks}"
        return f"topup_{method}"

    # При включённом роутере универсальные шлюзы схлопываются в одну кнопку;
    # остальные способы (Stars, крипта, прочие) остаются как есть.
    auto_route = _auto_route_available(amount_kopeks, router_source)
    if auto_route:
        auto_method = _AUTO_METHOD_BY_SOURCE.get(router_source, "auto_cart")
        keyboard.append(
            [_build_auto_pay_button(amount_kopeks, language, _build_callback(auto_method))]
        )
        has_direct_payment_methods = True

    if settings.TELEGRAM_STARS_ENABLED:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("PAYMENT_TELEGRAM_STARS", "⭐ Telegram Stars"),
                callback_data=_build_callback("stars")
            )
        ])
        has_direct_payment_methods = True

    if settings.is_yookassa_enabled() and not auto_route:
        if settings.YOOKASSA_SBP_ENABLED:
            keyboard.append([
                InlineKeyboardButton(
                    text=texts.t("PAYMENT_SBP_YOOKASSA", "🏦 Оплатить по СБП (YooKassa)"),
                    callback_data=_build_callback("yookassa_sbp"),
                )
            ])
            has_direct_payment_methods = True

        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("PAYMENT_CARD_YOOKASSA", "💳 Банковская карта (YooKassa)"),
                callback_data=_build_callback("yookassa"),
            )
        ])
        has_direct_payment_methods = True

    if settings.TRIBUTE_ENABLED and include_tribute:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("PAYMENT_CARD_TRIBUTE", "💳 Банковская карта (Tribute)"),
                callback_data=_build_callback("tribute")
            )
        ])
        has_direct_payment_methods = True

    if settings.is_mulenpay_enabled():
        mulenpay_name = settings.get_mulenpay_display_name()
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t(
                    "PAYMENT_CARD_MULENPAY",
                    "💳 Банковская карта ({mulenpay_name})",
                ).format(mulenpay_name=mulenpay_name),
                callback_data=_build_callback("mulenpay")
            )
        ])
        has_direct_payment_methods = True

    if settings.is_wata_enabled() and not auto_route:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("PAYMENT_CARD_WATA", "💳 Банковская карта (WATA)"),
                callback_data=_build_callback("wata")
            )
        ])
        has_direct_payment_methods = True

    if settings.is_pal24_enabled():
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("PAYMENT_CARD_PAL24", "🏦 СБП (PayPalych)"),
                callback_data=_build_callback("pal24")
            )
        ])
        has_direct_payment_methods = True

    if (
        settings.is_platega_enabled()
        and settings.get_platega_active_methods()
        and not settings.is_platega_universal_enabled()
        and not auto_route
    ):
        platega_name = settings.get_platega_display_name()
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("PAYMENT_PLATEGA", "💳 СБП/Банковская карта"),
                callback_data=_build_callback("platega"),
            )
        ])
        has_direct_payment_methods = True

    if settings.is_platega_universal_enabled() and not auto_route:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t(
                    "PAYMENT_PLATEGA_UNIVERSAL",
                    "💳 Карта / СБП / Крипто",
                ),
                callback_data=_build_callback("platega_universal"),
            )
        ])
        has_direct_payment_methods = True

    if settings.is_heleket_enabled():
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("PAYMENT_HELEKET", "🪙 Криптовалюта (Heleket)"),
                callback_data=_build_callback("heleket")
            )
        ])
        has_direct_payment_methods = True

    if settings.is_cloudpayments_enabled():
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("PAYMENT_CLOUDPAYMENTS", "💳 Банковская карта (CloudPayments)"),
                callback_data=_build_callback("cloudpayments")
            )
        ])
        has_direct_payment_methods = True

    if not keyboard:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("PAYMENTS_TEMPORARILY_UNAVAILABLE", "⚠️ Способы оплаты временно недоступны"),
                callback_data="payment_methods_unavailable"
            )
        ])

    back_callback = "balance_topup_reset" if amount_kopeks > 0 else "back_to_menu"
    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data=back_callback)
    ])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_partial_payment_methods_keyboard(
    shortfall_kopeks: int,
    language: str = DEFAULT_LANGUAGE,
    back_callback: str = "subscription_tariffs",
) -> InlineKeyboardMarkup:
    """Способы доплаты при частичной оплате тарифа с баланса.

    Строится поверх get_payment_methods_keyboard: сумма каждого метода
    поднимается до его минимума (излишек ляжет на баланс), Tribute исключается
    (не умеет счёт на фиксированную сумму).
    """
    from app.services.tariff_partial_payment_service import clamp_invoice_amount

    texts = get_texts(language)
    base = get_payment_methods_keyboard(
        max(1, int(shortfall_kopeks)), language, router_source="tariff_partial"
    )

    rows = []
    for row in base.inline_keyboard:
        new_row = []
        for button in row:
            data = button.callback_data or ""
            if not data.startswith("topup_amount|"):
                if data == "balance_topup_reset":
                    button = InlineKeyboardButton(text=texts.BACK, callback_data=back_callback)
                new_row.append(button)
                continue
            try:
                _, method, _ = data.split("|", 2)
            except ValueError:
                new_row.append(button)
                continue
            if method == "tribute":
                continue
            invoice_kopeks = clamp_invoice_amount(method, shortfall_kopeks, "tariff_partial")
            text = button.text
            if invoice_kopeks != shortfall_kopeks:
                text += texts.t(
                    "TARIFF_PARTIAL_MIN_INVOICE_SUFFIX", " · счёт {amount}₽"
                ).format(amount=int(round(invoice_kopeks / 100)))
            new_row.append(
                InlineKeyboardButton(
                    text=text,
                    callback_data=f"topup_amount|{method}|{invoice_kopeks}",
                )
            )
        if new_row:
            rows.append(new_row)

    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_yookassa_payment_keyboard(
    payment_id: str, 
    amount_kopeks: int, 
    confirmation_url: str,
    language: str = DEFAULT_LANGUAGE
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.t("PAY_NOW_BUTTON", "💳 Оплатить"),
                url=confirmation_url
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("CHECK_STATUS_BUTTON", "📊 Проверить статус"),
                callback_data=f"check_yookassa_status_{payment_id}"
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("MY_BALANCE_BUTTON", "💰 Мой баланс"),
                callback_data="menu_balance"
            )
        ]
    ])

def get_autopay_notification_keyboard(subscription_id: int, language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)

    return InlineKeyboardMarkup(inline_keyboard=[
        [
            build_miniapp_or_callback_button(
                text=texts.t("TOPUP_BALANCE_BUTTON", "💳 Пополнить баланс"),
                callback_data="balance_topup"
            )
        ],
        [
            build_miniapp_or_callback_button(
                text=texts.t("MY_SUBSCRIPTION_BUTTON", "📱 Моя подписка"),
                callback_data="subscription"
            )
        ]
    ])

def get_subscription_expiring_keyboard(subscription_id: int, language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)

    return InlineKeyboardMarkup(inline_keyboard=[
        [
            build_miniapp_or_callback_button(
                text=texts.MENU_EXTEND_SUBSCRIPTION,
                callback_data="subscription_extend"
            )
        ],
        [
            build_miniapp_or_callback_button(
                text=texts.t("TOPUP_BALANCE_BUTTON", "💳 Пополнить баланс"),
                callback_data="balance_topup"
            )
        ],
        [
            build_miniapp_or_callback_button(
                text=texts.t("MY_SUBSCRIPTION_BUTTON", "📱 Моя подписка"),
                callback_data="subscription"
            )
        ]
    ])

def get_support_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    try:
        from app.services.support_settings_service import SupportSettingsService
        tickets_enabled = SupportSettingsService.is_tickets_enabled()
        contact_enabled = SupportSettingsService.is_contact_enabled()
    except Exception:
        tickets_enabled = True
        contact_enabled = True
    rows: list[list[InlineKeyboardButton]] = []
    # Tickets
    if tickets_enabled:
        rows.append([
            InlineKeyboardButton(
                text=texts.t("CREATE_TICKET_BUTTON", "🎫 Создать тикет"),
                callback_data="create_ticket"
            )
        ])
        rows.append([
            InlineKeyboardButton(
                text=texts.t("MY_TICKETS_BUTTON", "📋 Мои тикеты"),
                callback_data="my_tickets"
            )
        ])
    # Direct contact
    if contact_enabled and settings.get_support_contact_url():
        rows.append([
            InlineKeyboardButton(
                text=texts.t("CONTACT_SUPPORT_BUTTON", "💬 Связаться с поддержкой"),
                url=settings.get_support_contact_url() or "https://t.me/"
            )
        ])
    rows.append([InlineKeyboardButton(text=texts.BACK, callback_data="back_to_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_pagination_keyboard(
    current_page: int,
    total_pages: int,
    callback_prefix: str,
    language: str = DEFAULT_LANGUAGE
) -> List[List[InlineKeyboardButton]]:
    texts = get_texts(language)
    keyboard = []
    
    if total_pages > 1:
        row = []
        
        if current_page > 1:
            row.append(InlineKeyboardButton(
                text=texts.t("PAGINATION_PREV", "⬅️"),
                callback_data=f"{callback_prefix}_page_{current_page - 1}"
            ))
        
        row.append(InlineKeyboardButton(
            text=f"{current_page}/{total_pages}",
            callback_data="current_page"
        ))
        
        if current_page < total_pages:
            row.append(InlineKeyboardButton(
                text=texts.t("PAGINATION_NEXT", "➡️"),
                callback_data=f"{callback_prefix}_page_{current_page + 1}"
            ))
        
        keyboard.append(row)
    
    return keyboard

def get_confirmation_keyboard(
    confirm_data: str,
    cancel_data: str = "cancel",
    language: str = DEFAULT_LANGUAGE
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=texts.YES, callback_data=confirm_data),
            InlineKeyboardButton(text=texts.NO, callback_data=cancel_data)
        ]
    ])


def get_autopay_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(text=texts.t("ENABLE_BUTTON", "✅ Включить"), callback_data="autopay_enable"),
            InlineKeyboardButton(text=texts.t("DISABLE_BUTTON", "❌ Выключить"), callback_data="autopay_disable")
        ],
        [
            InlineKeyboardButton(text=texts.BACK, callback_data="subscription")
        ]
    ])


def get_autopay_days_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = []
    
    for days in [1, 3, 7, 14]:
        keyboard.append([
            InlineKeyboardButton(
                text=f"{days} {_get_days_word(days)}",
                callback_data=f"autopay_days_{days}"
            )
        ])
    
    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="subscription_autopay")
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def _get_days_word(days: int) -> str:
    if days % 10 == 1 and days % 100 != 11:
        return "день"
    if 2 <= days % 10 <= 4 and not (12 <= days % 100 <= 14):
        return "дня"
    return "дней"



# Deprecated: get_extend_subscription_keyboard() was removed.
# Use get_extend_subscription_keyboard_with_prices() instead for personalized pricing.


def get_add_traffic_keyboard(
    language: str = DEFAULT_LANGUAGE,
    subscription_end_date: datetime = None,
    discount_percent: int = 0,
) -> InlineKeyboardMarkup:
    from app.utils.pricing_utils import get_remaining_months
    from app.config import settings
    texts = get_texts(language)
    
    months_multiplier = 1
    period_text = ""
    if subscription_end_date:
        months_multiplier = get_remaining_months(subscription_end_date)
        if months_multiplier > 1:
            period_text = f" (за {months_multiplier} мес)"
    
    packages = settings.get_traffic_packages()
    enabled_packages = [pkg for pkg in packages if pkg['enabled']]
    
    if not enabled_packages:
        return InlineKeyboardMarkup(inline_keyboard=[
            [InlineKeyboardButton(
                text=texts.t("NO_TRAFFIC_PACKAGES", "❌ Нет доступных пакетов"),
                callback_data="no_traffic_packages"
            )],
            [InlineKeyboardButton(
                text=texts.BACK,
                callback_data="subscription"
            )]
        ])
    
    buttons = []
    
    for package in enabled_packages:
        gb = package['gb']
        price_per_month = package['price']
        discounted_per_month, discount_per_month = apply_percentage_discount(
            price_per_month,
            discount_percent,
        )
        total_price = discounted_per_month * months_multiplier
        total_discount = discount_per_month * months_multiplier

        if gb == 0:
            if language == "ru":
                text = f"♾️ Безлимитный трафик - {total_price//100} ₽{period_text}"
            else:
                text = f"♾️ Unlimited traffic - {total_price//100} ₽{period_text}"
        else:
            if language == "ru":
                text = f"📊 +{gb} ГБ трафика - {total_price//100} ₽{period_text}"
            else:
                text = f"📊 +{gb} GB traffic - {total_price//100} ₽{period_text}"

        if discount_percent > 0 and total_discount > 0:
            text += f" (скидка {discount_percent}%: -{total_discount//100}₽)"

        buttons.append([
            InlineKeyboardButton(text=text, callback_data=f"add_traffic_{gb}")
        ])
    
    buttons.append([
        InlineKeyboardButton(
            text=texts.BACK,
            callback_data="subscription"
        )
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=buttons)
    
def get_change_devices_keyboard(
    current_devices: int,
    language: str = DEFAULT_LANGUAGE,
    subscription_end_date: datetime = None,
    discount_percent: int = 0,
    back_callback: str = "subscription_settings",
) -> InlineKeyboardMarkup:
    from app.utils.pricing_utils import get_remaining_months
    from app.config import settings
    texts = get_texts(language)
    
    months_multiplier = 1
    period_text = ""
    if subscription_end_date:
        months_multiplier = get_remaining_months(subscription_end_date)
        if months_multiplier > 1:
            period_text = f" (за {months_multiplier} мес)"
    
    device_price_per_month = settings.PRICE_PER_DEVICE
    
    buttons = []
    
    min_devices = 1 
    max_devices = settings.MAX_DEVICES_LIMIT if settings.MAX_DEVICES_LIMIT > 0 else 20
    
    start_range = max(1, min(current_devices - 3, max_devices - 6))
    end_range = min(max_devices + 1, max(current_devices + 4, 7))
    
    for devices_count in range(start_range, end_range):
        if devices_count == current_devices:
            emoji = "✅"
            action_text = " (текущее)"
            price_text = ""
        elif devices_count > current_devices:
            emoji = "➕"
            additional_devices = devices_count - current_devices
            
            current_chargeable = max(0, current_devices - settings.DEFAULT_DEVICE_LIMIT)
            new_chargeable = max(0, devices_count - settings.DEFAULT_DEVICE_LIMIT)
            chargeable_devices = new_chargeable - current_chargeable
            
            if chargeable_devices > 0:
                # Calculate proportional price based on remaining days
                remaining_days = 0
                if subscription_end_date:
                    now = datetime.utcnow()
                    if subscription_end_date > now:
                        remaining_days = (subscription_end_date - now).days
                
                # Use at least 1 day if there is any time remaining but less than 24h, or 0 if expired
                if subscription_end_date and subscription_end_date > datetime.utcnow() and remaining_days == 0:
                    remaining_days = 1

                price_original = int((chargeable_devices * settings.PRICE_PER_DEVICE * remaining_days) / 30)
                
                discounted_total, discount_total = apply_percentage_discount(
                    price_original,
                    discount_percent,
                )
                
                price_text = f" (+{texts.format_price(discounted_total)}{period_text})"
                if discount_total > 0:
                    price_text += (
                        f" (скидка {discount_percent}%:"
                        f" -{texts.format_price(discount_total)})"
                    )
                action_text = ""
            else:
                price_text = " (бесплатно)"
                action_text = ""
        else:
            emoji = "➖"
            action_text = ""
            price_text = " (без возврата)"
        
        button_text = f"{emoji} {devices_count} устр.{action_text}{price_text}"
        
        buttons.append([
            InlineKeyboardButton(text=button_text, callback_data=f"change_devices_{devices_count}")
        ])
    
    if current_devices < start_range or current_devices >= end_range:
        current_button = f"✅ {current_devices} устр. (текущее)"
        buttons.insert(0, [
            InlineKeyboardButton(text=current_button, callback_data=f"change_devices_{current_devices}")
        ])
    
    buttons.append([
        InlineKeyboardButton(
            text=texts.BACK,
            callback_data=back_callback
        )
    ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_confirm_change_devices_keyboard(new_devices_count: int, price: int, language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.t("CONFIRM_CHANGE_BUTTON", "✅ Подтвердить изменение"),
                callback_data=f"confirm_change_devices_{new_devices_count}_{price}"
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.CANCEL,
                callback_data="subscription_settings"
            )
        ]
    ])


def get_reset_traffic_confirm_keyboard(price_kopeks: int, language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    from app.config import settings
    
    if settings.is_traffic_fixed():
        return get_back_keyboard(language)
    
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=f"✅ Сбросить за {settings.format_price(price_kopeks)}", 
                callback_data="confirm_reset_traffic"
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("PENDING_CANCEL_BUTTON", "⌛ Отмена"),
                callback_data="subscription",
            )
        ]
    ])

def get_manage_countries_keyboard(
    countries: List[dict],
    selected: List[str],
    current_subscription_countries: List[str],
    language: str = DEFAULT_LANGUAGE,
    subscription_end_date: datetime = None,
    discount_percent: int = 0,
) -> InlineKeyboardMarkup:
    from app.utils.pricing_utils import get_remaining_months

    texts = get_texts(language)

    months_multiplier = 1
    if subscription_end_date:
        months_multiplier = get_remaining_months(subscription_end_date)
        logger.info(f"🔍 Расчет для управления странами: осталось {months_multiplier} месяцев до {subscription_end_date}")
    
    buttons = []
    total_cost = 0
    
    for country in countries:
        if not country.get('is_available', True):
            continue

        uuid = country['uuid']
        name = country['name']
        price_per_month = country['price_kopeks']

        discounted_per_month, discount_per_month = apply_percentage_discount(
            price_per_month,
            discount_percent,
        )

        if uuid in current_subscription_countries:
            if uuid in selected:
                icon = "✅"
            else:
                icon = "➖"
        else:
            if uuid in selected:
                icon = "➕"
                total_cost += discounted_per_month * months_multiplier
            else:
                icon = "⚪"

        if uuid not in current_subscription_countries and uuid in selected:
            total_price = discounted_per_month * months_multiplier
            if months_multiplier > 1:
                price_text = (
                    f" ({discounted_per_month//100}₽/мес × {months_multiplier} = {total_price//100}₽)"
                )
                logger.info(
                    "🔍 Сервер %s: %.2f₽/мес × %s мес = %.2f₽ (скидка %.2f₽)",
                    name,
                    discounted_per_month / 100,
                    months_multiplier,
                    total_price / 100,
                    (discount_per_month * months_multiplier) / 100,
                )
            else:
                price_text = f" ({total_price//100}₽)"
            if discount_percent > 0 and discount_per_month * months_multiplier > 0:
                price_text += (
                    f" (скидка {discount_percent}%:"
                    f" -{(discount_per_month * months_multiplier)//100}₽)"
                )
            display_name = f"{icon} {name}{price_text}"
        else:
            display_name = f"{icon} {name}"
        
        buttons.append([
            InlineKeyboardButton(
                text=display_name,
                callback_data=f"country_manage_{uuid}"
            )
        ])
    
    if total_cost > 0:
        apply_text = f"✅ Применить изменения ({total_cost//100} ₽)"
        logger.info(f"🔍 Общая стоимость новых серверов: {total_cost/100}₽")
    else:
        apply_text = "✅ Применить изменения"
    
    buttons.append([
        InlineKeyboardButton(text=apply_text, callback_data="countries_apply")
    ])
    
    buttons.append([
        InlineKeyboardButton(
            text=texts.BACK,
            callback_data="subscription"
        )
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_device_selection_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    from app.config import settings
    texts = get_texts(language)
    
    keyboard = [
        [
            InlineKeyboardButton(text=texts.t("DEVICE_GUIDE_IOS", "📱 iOS (iPhone/iPad)"), callback_data="device_guide_ios"),
            InlineKeyboardButton(text=texts.t("DEVICE_GUIDE_ANDROID", "🤖 Android"), callback_data="device_guide_android")
        ],
        [
            InlineKeyboardButton(text=texts.t("DEVICE_GUIDE_WINDOWS", "💻 Windows"), callback_data="device_guide_windows"),
            InlineKeyboardButton(text=texts.t("DEVICE_GUIDE_MAC", "🎯 macOS"), callback_data="device_guide_mac")
        ],
        [
            InlineKeyboardButton(text=texts.t("DEVICE_GUIDE_ANDROID_TV", "📺 Android TV"), callback_data="device_guide_tv"),
            InlineKeyboardButton(text=texts.t("DEVICE_GUIDE_APPLE_TV", "📺 Apple TV"), callback_data="device_guide_appletv")
        ]
    ]
    
    if settings.CONNECT_BUTTON_MODE == "guide":
        keyboard.append([
            InlineKeyboardButton(text=texts.t("SHOW_SUBSCRIPTION_LINK", "📋 Показать ссылку подписки"), callback_data="open_subscription_link")
        ])
    
    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="subscription")
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_connection_guide_keyboard(
    subscription_url: str,
    app: dict,
    device_type: str,
    language: str = DEFAULT_LANGUAGE,
    has_other_apps: bool = False,
    raw_subscription_url: Optional[str] = None,
) -> InlineKeyboardMarkup:
    from app.handlers.subscription import create_deep_link
    texts = get_texts(language)

    keyboard = []

    if 'installationStep' in app and 'buttons' in app['installationStep']:
        app_buttons = []
        for button in app['installationStep']['buttons']:
            button_text = _get_localized_value(button.get('buttonText'), language)
            button_link = button.get('buttonLink')

            if not button_text or not button_link:
                continue

            app_buttons.append(
                InlineKeyboardButton(text=f"📥 {button_text}", url=button_link)
            )
            if len(app_buttons) == 2:
                keyboard.append(app_buttons)
                app_buttons = []

        if app_buttons:
            keyboard.append(app_buttons)

    additional_before_buttons = _build_additional_buttons(
        app.get('additionalBeforeAddSubscriptionStep'),
        language,
    )

    for button in additional_before_buttons:
        keyboard.append([button])

    connect_link = create_deep_link(app, subscription_url, raw_subscription_url)

    if connect_link:
        connect_button = InlineKeyboardButton(
            text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
            url=connect_link,
        )
    elif settings.is_happ_cryptolink_mode():
        connect_button = InlineKeyboardButton(
            text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
            callback_data="open_subscription_link",
        )
    else:
        connect_button = InlineKeyboardButton(
            text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
            url=subscription_url,
        )

    keyboard.append([connect_button])

    additional_after_buttons = _build_additional_buttons(
        app.get('additionalAfterAddSubscriptionStep'),
        language,
    )

    for button in additional_after_buttons:
        keyboard.append([button])

    if has_other_apps:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("OTHER_APPS_BUTTON", "📋 Другие приложения"),
                callback_data=f"app_list_{device_type}",
            )
        ])

    keyboard.extend([
        [
            InlineKeyboardButton(text=texts.t("CHOOSE_ANOTHER_DEVICE", "📱 Выбрать другое устройство"), callback_data="subscription_connect")
        ],
        [
            InlineKeyboardButton(text=texts.t("BACK_TO_SUBSCRIPTION", "⬅️ К подписке"), callback_data="subscription")
        ]
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_app_selection_keyboard(
    device_type: str, 
    apps: list, 
    language: str = DEFAULT_LANGUAGE
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = []
    
    for app in apps:
        app_name = app['name']
        if app.get('isFeatured', False):
            app_name = f"⭐ {app_name}"
        
        keyboard.append([
            InlineKeyboardButton(
                text=app_name, 
                callback_data=f"app_{device_type}_{app['id']}"
            )
        ])
    
    keyboard.extend([
        [
            InlineKeyboardButton(text=texts.t("CHOOSE_ANOTHER_DEVICE", "📱 Выбрать другое устройство"), callback_data="subscription_connect")
        ],
        [
            InlineKeyboardButton(text=texts.t("BACK_TO_SUBSCRIPTION", "⬅️ К подписке"), callback_data="subscription")
        ]
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_specific_app_keyboard(
    subscription_url: str,
    app: dict,
    device_type: str,
    language: str = DEFAULT_LANGUAGE,
    raw_subscription_url: Optional[str] = None,
) -> InlineKeyboardMarkup:
    from app.handlers.subscription import create_deep_link
    texts = get_texts(language)

    keyboard = []

    if 'installationStep' in app and 'buttons' in app['installationStep']:
        app_buttons = []
        for button in app['installationStep']['buttons']:
            button_text = _get_localized_value(button.get('buttonText'), language)
            button_link = button.get('buttonLink')

            if not button_text or not button_link:
                continue

            app_buttons.append(
                InlineKeyboardButton(text=f"📥 {button_text}", url=button_link)
            )
            if len(app_buttons) == 2:
                keyboard.append(app_buttons)
                app_buttons = []

        if app_buttons:
            keyboard.append(app_buttons)

    additional_before_buttons = _build_additional_buttons(
        app.get('additionalBeforeAddSubscriptionStep'),
        language,
    )

    for button in additional_before_buttons:
        keyboard.append([button])

    connect_link = create_deep_link(app, subscription_url, raw_subscription_url)

    if connect_link:
        connect_button = InlineKeyboardButton(
            text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
            url=connect_link,
        )
    elif settings.is_happ_cryptolink_mode():
        connect_button = InlineKeyboardButton(
            text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
            callback_data="open_subscription_link",
        )
    else:
        connect_button = InlineKeyboardButton(
            text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
            url=subscription_url,
        )

    keyboard.append([connect_button])

    additional_after_buttons = _build_additional_buttons(
        app.get('additionalAfterAddSubscriptionStep'),
        language,
    )

    for button in additional_after_buttons:
        keyboard.append([button])

    keyboard.extend([
        [
            InlineKeyboardButton(text=texts.t("OTHER_APPS_BUTTON", "📋 Другие приложения"), callback_data=f"app_list_{device_type}")
        ],
        [
            InlineKeyboardButton(text=texts.t("CHOOSE_ANOTHER_DEVICE", "📱 Выбрать другое устройство"), callback_data="subscription_connect")
        ],
        [
            InlineKeyboardButton(text=texts.t("BACK_TO_SUBSCRIPTION", "⬅️ К подписке"), callback_data="subscription")
        ]
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_extend_subscription_keyboard_with_prices(language: str, prices: dict) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = []

    available_periods = settings.get_available_renewal_periods()

    for days in available_periods:
        if days not in prices:
            continue

        price_info = prices[days]

        if isinstance(price_info, dict):
            final_price = price_info.get("final")
            original_price = price_info.get("original", 0)
            if final_price is None:
                final_price = price_info.get("original", 0)
        else:
            final_price = price_info
            original_price = price_info

        period_display = format_period_description(days, language)

        # Create PriceInfo from already calculated prices
        # Note: original_price and final_price are calculated in the handler
        discount_percent = 0
        if original_price > final_price and original_price > 0:
            discount_percent = ((original_price - final_price) * 100) // original_price

        price_info_obj = PriceInfo(
            base_price=original_price,
            final_price=final_price,
            discount_percent=discount_percent
        )

        # Format button using unified system
        button_text = format_price_button(
            period_label=period_display,
            price_info=price_info_obj,
            format_price_func=texts.format_price,
            emphasize=False,
            add_exclamation=False
        )

        keyboard.append([
            InlineKeyboardButton(
                text=button_text,
                callback_data=f"extend_period_{days}"
            )
        ])

    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="subscription")
    ])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_cryptobot_payment_keyboard(
    payment_id: str,
    local_payment_id: int,
    amount_usd: float,
    asset: str,
    bot_invoice_url: str,
    language: str = DEFAULT_LANGUAGE
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.t("PAY_WITH_COINS_BUTTON", "🪙 Оплатить"),
                url=bot_invoice_url
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("CHECK_STATUS_BUTTON", "📊 Проверить статус"),
                callback_data=f"check_cryptobot_{local_payment_id}"
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("MY_BALANCE_BUTTON", "💰 Мой баланс"),
                callback_data="menu_balance"
            )
        ]
    ])

def get_devices_management_keyboard(
    devices: List[dict], 
    pagination,
    language: str = DEFAULT_LANGUAGE
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    
    keyboard = []
    
    for i, device in enumerate(devices):
        platform = device.get('platform', 'Unknown')
        device_model = device.get('deviceModel', 'Unknown')
        device_info = f"{platform} - {device_model}"
        
        if len(device_info) > 25:
            device_info = device_info[:22] + "..."
        
        keyboard.append([
            InlineKeyboardButton(
                text=f"🔄 {device_info}",
                callback_data=f"reset_device_{i}_{pagination.page}"
            )
        ])
    
    if pagination.total_pages > 1:
        nav_row = []
        
        if pagination.has_prev:
            nav_row.append(
                InlineKeyboardButton(
                    text=texts.t("PAGINATION_PREV", "⬅️"),
                    callback_data=f"devices_page_{pagination.prev_page}"
                )
            )

        nav_row.append(
            InlineKeyboardButton(
                text=f"{pagination.page}/{pagination.total_pages}",
                callback_data="current_page"
            )
        )
        
        if pagination.has_next:
            nav_row.append(
                InlineKeyboardButton(
                    text=texts.t("PAGINATION_NEXT", "➡️"),
                    callback_data=f"devices_page_{pagination.next_page}"
                )
            )
        
        keyboard.append(nav_row)
    
    keyboard.append([
        InlineKeyboardButton(
            text="📲 Привязать устройство",
            callback_data="howto",
        )
    ])

    keyboard.append([
        InlineKeyboardButton(
            text=texts.t("RESET_ALL_DEVICES_BUTTON", "🔄 Сбросить все устройства"),
            callback_data="reset_all_devices"
        )
    ])
    
    keyboard.append([
        InlineKeyboardButton(
            text=texts.BACK,
            callback_data="main_menu"
        )
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_updated_subscription_settings_keyboard(
    language: str = DEFAULT_LANGUAGE,
    show_countries_management: bool = True,
    is_tiered: bool = False,
) -> InlineKeyboardMarkup:
    from app.config import settings

    texts = get_texts(language)
    keyboard = []

    if show_countries_management:
        keyboard.append([
            InlineKeyboardButton(text=texts.t("ADD_COUNTRIES_BUTTON", "🌐 Добавить страны"), callback_data="subscription_add_countries")
        ])

    if settings.is_traffic_selectable():
        keyboard.append([
            InlineKeyboardButton(text=texts.t("RESET_TRAFFIC_BUTTON", "🔄 Сбросить трафик"), callback_data="subscription_reset_traffic")
        ])
        keyboard.append([
            InlineKeyboardButton(text=texts.t("SWITCH_TRAFFIC_BUTTON", "🔄 Переключить трафик"), callback_data="subscription_switch_traffic")
        ])

    # On tiered plans device count is fixed by the plan, and the management entry lives on the Profile page.
    if not is_tiered:
        if settings.is_devices_selection_enabled():
            keyboard.append([
                InlineKeyboardButton(
                    text=texts.t("CHANGE_DEVICES_BUTTON", "📱 Изменить устройства"),
                    callback_data="subscription_change_devices"
                )
            ])

        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("MANAGE_DEVICES_BUTTON", "🔧 Управление устройствами"),
                callback_data="subscription_manage_devices"
            )
        ])

    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="subscription")
    ])

    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_device_unlink_confirm_keyboard(
    device_index: int,
    page: int,
    language: str = DEFAULT_LANGUAGE,
) -> InlineKeyboardMarkup:
    texts = get_texts(language)

    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.t("DEVICE_UNLINK_CONFIRM_BUTTON", "✅ Да"),
                callback_data=f"confirm_reset_device_{device_index}_{page}"
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("DEVICE_UNLINK_CANCEL_BUTTON", "❌ Нет"),
                callback_data=f"devices_page_{page}"
            )
        ]
    ])


def get_all_devices_reset_confirm_keyboard(
    language: str = DEFAULT_LANGUAGE,
) -> InlineKeyboardMarkup:
    texts = get_texts(language)

    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.t("DEVICE_RESET_ALL_CONFIRM_BUTTON", "✅ Да"),
                callback_data="confirm_reset_all_devices",
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("DEVICE_RESET_ALL_CANCEL_BUTTON", "❌ Нет"),
                callback_data="subscription_manage_devices",
            )
        ],
    ])


def get_device_management_help_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)

    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.t("DEVICE_CONNECTION_HELP", "❓ Как подключить устройство заново?"),
                callback_data="device_connection_help"
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("MANAGE_DEVICES_BUTTON", "🔧 Управление устройствами"),
                callback_data="subscription_manage_devices"
            )
        ],
        [
            InlineKeyboardButton(
                text=texts.t("BACK_TO_SUBSCRIPTION", "⬅️ К подписке"),
                callback_data="subscription"
            )
        ]
    ])


# ==================== TICKET KEYBOARDS ====================

def get_ticket_cancel_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.t("CANCEL_TICKET_CREATION", "❌ Отменить создание тикета"),
                callback_data="cancel_ticket_creation"
            )
        ]
    ])


def get_my_tickets_keyboard(
    tickets: List[dict],
    current_page: int = 1,
    total_pages: int = 1,
    language: str = DEFAULT_LANGUAGE,
    page_prefix: str = "my_tickets_page_"
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = []
    
    for ticket in tickets:
        status_emoji = ticket.get('status_emoji', '❓')
        # Override status emoji for closed tickets in admin list
        if ticket.get('is_closed', False):
            status_emoji = '✅'
        title = ticket.get('title', 'Без названия')[:25]
        button_text = f"{status_emoji} #{ticket['id']} {title}"
        
        keyboard.append([
            InlineKeyboardButton(
                text=button_text,
                callback_data=f"view_ticket_{ticket['id']}"
            )
        ])
    
    # Пагинация
    if total_pages > 1:
        nav_row = []
        
        if current_page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text=texts.t("PAGINATION_PREV", "⬅️"),
                    callback_data=f"{page_prefix}{current_page - 1}"
                )
            )
        
        nav_row.append(
            InlineKeyboardButton(
                text=f"{current_page}/{total_pages}",
                callback_data="current_page"
            )
        )
        
        if current_page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text=texts.t("PAGINATION_NEXT", "➡️"),
                    callback_data=f"{page_prefix}{current_page + 1}"
                )
            )
        
        keyboard.append(nav_row)
    
    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="menu_support")
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_ticket_view_keyboard(
    ticket_id: int,
    is_closed: bool = False,
    language: str = DEFAULT_LANGUAGE
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = []
    
    if not is_closed:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("REPLY_TO_TICKET", "💬 Ответить"),
                callback_data=f"reply_ticket_{ticket_id}"
            )
        ])
    
    if not is_closed:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("CLOSE_TICKET", "🔒 Закрыть тикет"),
                callback_data=f"close_ticket_{ticket_id}"
            )
        ])
    
    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="my_tickets")
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_ticket_reply_cancel_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.t("CANCEL_REPLY", "❌ Отменить ответ"),
                callback_data="cancel_ticket_reply"
            )
        ]
    ])


# ==================== ADMIN TICKET KEYBOARDS ====================

def get_admin_tickets_keyboard(
    tickets: List[dict],
    current_page: int = 1,
    total_pages: int = 1,
    language: str = DEFAULT_LANGUAGE,
    scope: str = "all",
    *,
    back_callback: str = "admin_submenu_support"
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = []
    
    # Разделяем открытые/закрытые
    open_rows = []
    closed_rows = []
    for ticket in tickets:
        status_emoji = ticket.get('status_emoji', '❓')
        if ticket.get('is_closed', False):
            status_emoji = '✅'
        user_name = ticket.get('user_name', 'Unknown')
        username = ticket.get('username')
        telegram_id = ticket.get('telegram_id')
        # Сформируем компактное отображение: Имя (@username | ID)
        name_parts = [user_name[:15]]
        contact_parts = []
        if username:
            contact_parts.append(f"@{username}")
        if telegram_id:
            contact_parts.append(str(telegram_id))
        if contact_parts:
            name_parts.append(f"({' | '.join(contact_parts)})")
        name_display = ' '.join(name_parts)
        title = ticket.get('title', 'Без названия')[:20]
        locked_emoji = ticket.get('locked_emoji', '')
        button_text = f"{status_emoji} #{ticket['id']} {locked_emoji} {name_display}: {title}".replace("  ", " ")
        row = [InlineKeyboardButton(text=button_text, callback_data=f"admin_view_ticket_{ticket['id']}")]
        if ticket.get('is_closed', False):
            closed_rows.append(row)
        else:
            open_rows.append(row)

    # Scope switcher
    switch_row = []
    switch_row.append(InlineKeyboardButton(text=texts.t("OPEN_TICKETS", "🔴 Открытые"), callback_data="admin_tickets_scope_open"))
    switch_row.append(InlineKeyboardButton(text=texts.t("CLOSED_TICKETS", "🟢 Закрытые"), callback_data="admin_tickets_scope_closed"))
    keyboard.append(switch_row)

    if open_rows and scope in ("all", "open"):
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("ADMIN_CLOSE_ALL_OPEN_TICKETS", "🔒 Закрыть все открытые"),
                callback_data="admin_tickets_close_all_open"
            )
        ])
        keyboard.append([InlineKeyboardButton(text=texts.t("OPEN_TICKETS_HEADER", "Открытые тикеты"), callback_data="noop")])
        keyboard.extend(open_rows)
    if closed_rows and scope in ("all", "closed"):
        keyboard.append([InlineKeyboardButton(text=texts.t("CLOSED_TICKETS_HEADER", "Закрытые тикеты"), callback_data="noop")])
        keyboard.extend(closed_rows)
    
    # Пагинация
    if total_pages > 1:
        nav_row = []
        
        if current_page > 1:
            nav_row.append(
                InlineKeyboardButton(
                    text=texts.t("PAGINATION_PREV", "⬅️"),
                    callback_data=f"admin_tickets_page_{scope}_{current_page - 1}"
                )
            )
        
        nav_row.append(
            InlineKeyboardButton(
                text=f"{current_page}/{total_pages}",
                callback_data="current_page"
            )
        )
        
        if current_page < total_pages:
            nav_row.append(
                InlineKeyboardButton(
                    text=texts.t("PAGINATION_NEXT", "➡️"),
                    callback_data=f"admin_tickets_page_{scope}_{current_page + 1}"
                )
            )
        
        keyboard.append(nav_row)
    
    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data=back_callback)
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_admin_ticket_view_keyboard(
    ticket_id: int,
    is_closed: bool = False,
    language: str = DEFAULT_LANGUAGE,
    *,
    is_user_blocked: bool = False
) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    keyboard = []
    
    if not is_closed:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("REPLY_TO_TICKET", "💬 Ответить"),
                callback_data=f"admin_reply_ticket_{ticket_id}"
            )
        ])
    
    if not is_closed:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("CLOSE_TICKET", "🔒 Закрыть тикет"),
                callback_data=f"admin_close_ticket_{ticket_id}"
            )
        ])
    
    # Блок-контролы: когда не заблокирован — показать два варианта, когда заблокирован — только "Разблокировать"
    if is_user_blocked:
        keyboard.append([
            InlineKeyboardButton(text=texts.t("UNBLOCK", "✅ Разблокировать"), callback_data=f"admin_unblock_user_ticket_{ticket_id}")
        ])
    else:
        keyboard.append([
            InlineKeyboardButton(text=texts.t("BLOCK_FOREVER", "🚫 Заблокировать"), callback_data=f"admin_block_user_perm_ticket_{ticket_id}"),
            InlineKeyboardButton(text=texts.t("BLOCK_BY_TIME", "⏳ Блок по времени"), callback_data=f"admin_block_user_ticket_{ticket_id}")
        ])
    
    keyboard.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="admin_tickets")
    ])
    
    return InlineKeyboardMarkup(inline_keyboard=keyboard)


def get_admin_ticket_reply_cancel_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [
            InlineKeyboardButton(
                text=texts.t("CANCEL_REPLY", "❌ Отменить ответ"),
                callback_data="cancel_admin_ticket_reply"
            )
        ]
    ])


# =================================================================================================
# NEW MENUS IMPLEMENTATION (Based on MENU_DOCUMENTATION.md)
# =================================================================================================

def get_welcome_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    """
    Экран 1: Приветственный экран
    """
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=texts.t("ACTIVATE_TRIAL_BUTTON", "✨ Активировать"), callback_data="trial_activate")],
        [InlineKeyboardButton(text=texts.t("MAIN_MENU_BUTTON", "⬅️Назад"), callback_data="main_menu")]
    ])

def get_new_main_menu_keyboard(
    balance_rub: float,
    trial_used: bool = False,
    trial_active: bool = False,
    has_active_subscription: bool = False,
    is_admin: bool = False,
    language: str = DEFAULT_LANGUAGE,
    use_premium_emoji: bool = False,
    paid_trial_offer: bool = False,
) -> InlineKeyboardMarkup:
    """
    Экран 2: Главное меню

    `paid_trial_offer` — пользователь в варианте A/B «доступ за 1 ₽»: вместо
    кнопки бесплатного триала показываем оффер.
    """
    texts = get_texts(language)
    keyboard = []

    # Бот-платформа для владельцев витрин: из VPN-режима — в создание своего бота
    # (в конструктор, если создание переведено туда).
    if settings.is_owner_platform_bot(current_bot_id()):
        from app.constructor import constructor_runtime

        create_text = texts.t("OWNER_MENU_CREATE_BOT_BUTTON", "🤖 Создать VPN бота")
        constructor_url = constructor_runtime.redirect_url()
        keyboard.append([
            InlineKeyboardButton(text=create_text, url=constructor_url)
            if constructor_url
            else InlineKeyboardButton(text=create_text, callback_data="wl_entry")
        ])
    
    if not trial_used and not trial_active and not has_active_subscription:
        if paid_trial_offer:
            keyboard.append([InlineKeyboardButton(
                text=texts.t("PAID_TRIAL_OFFER_BUTTON", "🎁 Активируй {days} доступа").format(
                    days=format_days_declension(settings.get_trial_paid_offer_access_days(), language),
                ),
                callback_data="paid_trial_offer"
            )])
        else:
            keyboard.append([InlineKeyboardButton(
                text=texts.t("MENU_TRIAL_BUTTON", "🎁 3 дня бесплатно"),
                callback_data="trial_activate"
            )])
        keyboard.append([InlineKeyboardButton(
            text=_premium_button_label(
                texts.t("MENU_CONNECT_BUTTON", "🚀 Подключить устройство"),
                use_premium_emoji,
                "🚀",
            ),
            callback_data="howto",
            icon_custom_emoji_id=(
                MAIN_MENU_CUSTOM_EMOJI_IDS["connect"] if use_premium_emoji else None
            ),
            style=ButtonStyle.SUCCESS,
        )])
    elif trial_active or has_active_subscription:
        keyboard.append([InlineKeyboardButton(
            text=_premium_button_label(
                texts.t("MENU_CONNECT_BUTTON", "🚀 Подключить устройство"),
                use_premium_emoji,
                "🚀",
            ),
            callback_data="howto",
            icon_custom_emoji_id=(
                MAIN_MENU_CUSTOM_EMOJI_IDS["connect"] if use_premium_emoji else None
            ),
            style=ButtonStyle.SUCCESS,
        )])
        
    if has_active_subscription:
        keyboard.append([
            InlineKeyboardButton(
                text=_premium_button_label(
                    texts.t("PROFILE_DEVICES_BUTTON", "📱 Мои устройства"),
                    use_premium_emoji,
                    "📱",
                ),
                callback_data="subscription_manage_devices",
                icon_custom_emoji_id=(
                    MAIN_MENU_CUSTOM_EMOJI_IDS["devices"] if use_premium_emoji else None
                ),
            )
        ])
    if has_active_subscription or trial_active:
        subscription_button = InlineKeyboardButton(
            text=_premium_button_label(
                texts.t("MENU_SUBSCRIPTION_BUTTON", "⚙️ Управление Подпиской"),
                use_premium_emoji,
                "⚙️",
                "⚙",
            ),
            callback_data="subscription",
            icon_custom_emoji_id=(
                MAIN_MENU_CUSTOM_EMOJI_IDS["subscription"] if use_premium_emoji else None
            ),
        )
    else:
        subscription_button = InlineKeyboardButton(
            text=_premium_button_label(
                texts.t("MAIN_MENU_ACTIVATE_SUBSCRIPTION_BUTTON", "✅ Активировать подписку"),
                use_premium_emoji,
                "✅",
            ),
            callback_data="sub_add_days",
            icon_custom_emoji_id=(
                MAIN_MENU_CUSTOM_EMOJI_IDS["subscription"] if use_premium_emoji else None
            ),
        )
    keyboard.append([subscription_button])
    keyboard.append([
        InlineKeyboardButton(
            text=_premium_button_label(
                texts.t("MENU_REFERRAL_BUTTON", "💲 Приглашай и зарабатывай"),
                use_premium_emoji,
                "💲",
            ),
            callback_data="referral",
            icon_custom_emoji_id=(
                MAIN_MENU_CUSTOM_EMOJI_IDS["referral"] if use_premium_emoji else None
            ),
        )
    ])
    keyboard.append([
        InlineKeyboardButton(
            text=_premium_button_label(
                texts.t("MENU_SUPPORT_BUTTON", "💬 Поддержка"),
                use_premium_emoji,
                "💬",
            ),
            callback_data="support",
            icon_custom_emoji_id=(
                MAIN_MENU_CUSTOM_EMOJI_IDS["support"] if use_premium_emoji else None
            ),
        ),
        InlineKeyboardButton(
            text=_premium_button_label(
                texts.t("MENU_PROFILE_BUTTON", "🪪 Профиль"),
                use_premium_emoji,
                "🪪",
            ),
            callback_data="profile",
            icon_custom_emoji_id=(
                MAIN_MENU_CUSTOM_EMOJI_IDS["profile"] if use_premium_emoji else None
            ),
        )
    ])

    # Веб-кабинет — для оплаты в браузере. Он под брендом Leto, поэтому
    # копикетам не показываем.
    cabinet_url = (settings.CABINET_BASE_URL or "").strip()
    if cabinet_url and not current_brand().is_copycat:
        keyboard.append([
            InlineKeyboardButton(
                text=texts.t("MENU_WEB_CABINET_BUTTON", "Личный Кабинет (WEB)"),
                url=cabinet_url,
            )
        ])

    if is_admin:
        keyboard.append([
            InlineKeyboardButton(
                text=_premium_button_label(
                    texts.MENU_ADMIN,
                    use_premium_emoji,
                    "🔧",
                ),
                callback_data="admin_panel",
                icon_custom_emoji_id=(
                    MAIN_MENU_CUSTOM_EMOJI_IDS["admin"] if use_premium_emoji else None
                ),
            )
        ])

    giveaway_row = get_giveaway_menu_row(use_premium_emoji)
    if giveaway_row:
        keyboard.append(giveaway_row)

    return InlineKeyboardMarkup(inline_keyboard=keyboard)

def get_activation_keyboard(happ_link_shown: bool = False, language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    """
    Экран 3: Экран активации подписки
    """
    texts = get_texts(language)
    buttons = [
        [
            # Incy выпилили из RU App Store.
            # InlineKeyboardButton(text="🍎 iOS (Incy)", url=settings.get_incy_download_link())
            InlineKeyboardButton(text="🍎 iOS (Happ)", url=HAPP_APP_DOWNLOAD_LINK_IOS)
        ],
        [
            InlineKeyboardButton(text="🤖 Android", url="https://play.google.com/store/apps/details?id=com.happproxy&hl=ru"),
            InlineKeyboardButton(text="💻 Windows", url="https://github.com/Happ-proxy/happ-desktop/releases/latest/download/setup-Happ.x64.exe")
        ]
    ]

    if happ_link_shown:
        buttons.append([InlineKeyboardButton(text=texts.t("HIDE_LINK_BUTTON", "🙈 Скрыть ссылку"), callback_data="hide_link_activated")])
    else:
        buttons.append([InlineKeyboardButton(text=texts.t("SHOW_LINK_BUTTON", "🔗 Показать ссылку"), callback_data="show_link_activated")])
        
    buttons.append([InlineKeyboardButton(text=texts.t("VIDEO_INSTRUCTION_BUTTON", "🎥 Видео инструкция"), url="https://t.me/+ua95WK9beKZkNDAy")])
    buttons.append([InlineKeyboardButton(text=texts.t("MAIN_MENU_BUTTON", "⬅️Назад"), callback_data="main_menu")])
    
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_onboarding_welcome_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    """Onboarding screen with direct links to the Connect platform submenus."""
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🤖 Android", callback_data="connect_platform_android")],
        [InlineKeyboardButton(text="🍎 iPhone/MacOS", callback_data="connect_platform_apple")],
        [InlineKeyboardButton(text="💻 Windows", callback_data="connect_platform_windows")],
        [InlineKeyboardButton(
            text=texts.t("ONBOARDING_MAIN_MENU_BUTTON", "🏠 Основное меню"),
            callback_data="main_menu",
        )],
    ])


def get_connection_platform_keyboard(
    language: str = DEFAULT_LANGUAGE,
) -> InlineKeyboardMarkup:
    """Platform selection for the Connect menu."""
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="🤖 Android", callback_data="connect_platform_android")],
        [InlineKeyboardButton(text="🍎 iPhone/MacOS", callback_data="connect_platform_apple")],
        [InlineKeyboardButton(text="💻 Windows", callback_data="connect_platform_windows")],
        [InlineKeyboardButton(text="📺 Android TV", callback_data="connect_platform_androidtv")],
        [InlineKeyboardButton(
            text=texts.t("SUB_SHARE_ACCESS_BUTTON", "🔗 Поделиться доступом"),
            callback_data="connect_share_access",
        )],
        [InlineKeyboardButton(
            text=texts.t("CONNECT_MAIN_MENU_BUTTON", "🏠 Основное меню"),
            callback_data="main_menu",
        )],
    ])


def get_connect_android_keyboard(
    language: str = DEFAULT_LANGUAGE,
    telegram_id: Optional[int] = None,
    happ_transfer_url: Optional[str] = None,
    bind_code: Optional[str] = None,
) -> InlineKeyboardMarkup:
    """Android-specific Connect menu actions.

    bind_code, when given, rides in the Play link so the app signs in on first
    launch without the sign-in screen (see build_personal_play_link).
    """
    texts = get_texts(language)
    buttons: List[List[InlineKeyboardButton]] = []
    leto_url = (
        build_personal_play_link(settings.LETO_APP_DOWNLOAD_LINK_ANDROID, telegram_id, bind_code)
        if current_brand().has_own_app
        else None
    )
    if leto_url:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("CONNECT_DOWNLOAD_LETO_BUTTON", "☀️ Скачать {project_name} VPN"),
                url=leto_url,
            )
        ])
    else:
        # Витрина без своего приложения: Android-пользователю нужен Happ.
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("CONNECT_DOWNLOAD_HAPP_ANDROID_BUTTON", "🤖 Скачать Happ"),
                url=HAPP_ANDROID_PLAY_URL,
            )
        ])
    if happ_transfer_url:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("CONNECT_TRANSFER_HAPP_BUTTON", "🛠 Передать ключ в Happ"),
                url=happ_transfer_url,
            )
        ])
    buttons.append([
        InlineKeyboardButton(text=texts.BACK, callback_data="howto")
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_connect_apple_keyboard(
    language: str = DEFAULT_LANGUAGE,
    incy_transfer_url: Optional[str] = None,
    happ_transfer_url: Optional[str] = None,
) -> InlineKeyboardMarkup:
    """iPhone/macOS-specific Connect menu actions."""
    texts = get_texts(language)
    buttons: List[List[InlineKeyboardButton]] = []

    # Happ leads on this screen: it's the app most people install here, so
    # download + key-transfer come first, ahead of Incy.
    # One Happ button: the RU App Store has no Happ right now, so the international
    # listing is the only one to offer.
    buttons.append(
        [InlineKeyboardButton(
            text=texts.t("CONNECT_DOWNLOAD_HAPP_IOS_BUTTON", "🍎 Скачать Happ"),
            url=HAPP_APP_DOWNLOAD_LINK_IOS,
        )]
    )
    if happ_transfer_url:
        buttons.append(
            [InlineKeyboardButton(
                text=texts.t("CONNECT_TRANSFER_HAPP_BUTTON", "🛠 Передать ключ в Happ"),
                url=happ_transfer_url,
            )]
        )

    # Incy выпилили из RU App Store.
    # buttons.append(
    #     [InlineKeyboardButton(
    #         text=texts.t("CONNECT_DOWNLOAD_INCY_BUTTON", "🍏 Скачать Incy (RU App Store)"),
    #         url=settings.get_incy_download_link(),
    #     )]
    # )
    # if incy_transfer_url:
    #     buttons.append(
    #         [InlineKeyboardButton(
    #             text=texts.t("CONNECT_TRANSFER_INCY_BUTTON", "🛠 Передать ключ в Incy"),
    #             url=incy_transfer_url,
    #         )]
    #     )

    buttons.append([InlineKeyboardButton(text=texts.BACK, callback_data="howto")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_connect_windows_keyboard(
    language: str = DEFAULT_LANGUAGE,
    happ_transfer_url: Optional[str] = None,
) -> InlineKeyboardMarkup:
    """Windows-specific Connect menu actions."""
    texts = get_texts(language)
    buttons: List[List[InlineKeyboardButton]] = []
    # Our own client leads, mirroring Android. Read the setting directly rather than
    # through build_personal_play_link: that one appends a Play Store install
    # referrer, which is meaningless on a direct .exe download.
    # The link is optional in config, so when it is unset the menu falls back to
    # Happ alone instead of offering a dead button.
    # Buttons are grouped per app, in the order the caption describes them: both
    # Leto actions, then both Happ ones. Read the download setting directly rather
    # than through build_personal_play_link — that one appends a Play Store install
    # referrer, which is meaningless on a direct .exe download.
    leto_url = (
        (settings.LETO_APP_DOWNLOAD_LINK_WINDOWS or "").strip()
        if current_brand().has_own_app
        else ""
    )
    if leto_url:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("CONNECT_DOWNLOAD_LETO_WINDOWS_BUTTON", "☀️ Скачать {project_name} App"),
                url=leto_url,
            )
        ])
    # Показывается всегда, когда приложение у бренда своё: здесь живут
    # предупреждения установщика, и пропасть вместе с незаданной ссылкой на
    # скачивание они не должны. Витрине без своего приложения этот гайд не нужен.
    if current_brand().has_own_app:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("CONNECT_WINDOWS_GUIDE_BUTTON", "❓ Проблемы с {project_name} App"),
                # Percent-encoded: Telegram rejects non-ASCII in button URLs. The
                # double hyphen is GitHub's anchor for the em dash in the heading.
                url=(
                    "https://github.com/letohq/Leto-Desktop"
                    "#%D0%BF%D1%80%D0%B5%D0%B4%D1%83%D0%BF%D1%80%D0%B5%D0%B6%D0%B4"
                    "%D0%B5%D0%BD%D0%B8%D1%8F-%D0%BF%D1%80%D0%B8-%D1%83%D1%81%D1%82"
                    "%D0%B0%D0%BD%D0%BE%D0%B2%D0%BA%D0%B5--%D1%8D%D1%82%D0%BE-"
                    "%D0%BD%D0%BE%D1%80%D0%BC%D0%B0%D0%BB%D1%8C%D0%BD%D0%BE"
                ),
            )
        ])
    buttons.append([
        InlineKeyboardButton(
            text=texts.t("CONNECT_DOWNLOAD_HAPP_WINDOWS_BUTTON", "💻 Скачать Happ"),
            url="https://github.com/Happ-proxy/happ-desktop/releases/latest/download/setup-Happ.x64.exe",
        )
    ])
    if happ_transfer_url:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("CONNECT_TRANSFER_HAPP_BUTTON", "🛠 Передать ключ в Happ"),
                url=happ_transfer_url,
            )
        ])
    buttons.append([InlineKeyboardButton(text=texts.BACK, callback_data="howto")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_connect_android_tv_keyboard(
    language: str = DEFAULT_LANGUAGE,
) -> InlineKeyboardMarkup:
    """Android TV Connect menu actions.

    Only Back by default. A phone cannot install anything onto the TV, so a
    download button here would be a dead end — the user searches the TV's own
    Google Play instead. There is no pairing button either: the TV shows the QR
    and the code, and the instructions to follow are on the TV screen itself.

    The optional Play link is shown only when configured, for people who want to
    open the listing on their phone first.
    """
    texts = get_texts(language)
    buttons: List[List[InlineKeyboardButton]] = []
    play_url = (
        (settings.LETO_APP_DOWNLOAD_LINK_ANDROID_TV or "").strip()
        if current_brand().has_own_app
        else ""
    )
    if play_url:
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("CONNECT_DOWNLOAD_LETO_TV_BUTTON", "📺 Открыть в Google Play"),
                url=play_url,
            )
        ])
    buttons.append([InlineKeyboardButton(text=texts.BACK, callback_data="howto")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_onboarding_device_selection_keyboard(
    language: str = DEFAULT_LANGUAGE,
) -> InlineKeyboardMarkup:
    """
    Onboarding Screen 2: Device selection (4 buttons).

    Шаринг доступа находится в меню «Подключиться» (connect_share_access) —
    здесь только выбор платформы.
    """
    texts = get_texts(language)
    buttons: List[List[InlineKeyboardButton]] = []
    buttons.extend([
        [InlineKeyboardButton(text="🍎 iPhone/MacOS", callback_data="onboarding_device_iphone")],
        [InlineKeyboardButton(text="🤖 Android", callback_data="onboarding_device_android")],
        [InlineKeyboardButton(text="💻 Windows", callback_data="onboarding_device_windows")],
        [InlineKeyboardButton(text=texts.BACK, callback_data="main_menu")],
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_onboarding_connection_keyboard(
    device_type: str,
    language: str = DEFAULT_LANGUAGE,
    subscription_link: Optional[str] = None,
    telegram_id: Optional[int] = None,
    raw_subscription_link: Optional[str] = None,
    bind_code: Optional[str] = None,
) -> InlineKeyboardMarkup:
    """
    Onboarding Screen 3: Device-specific connection instructions.
    device_type: 'iphone', 'android', 'windows', or 'macos'
    telegram_id personalizes the Google Play link (Install Referrer attribution);
    bind_code adds first-launch sign-in to it (see build_personal_play_link).
    На Apple-платформах подключение идёт через наше приложение Incy —
    обычной ссылкой подписки (incy://add/{link}), без криптоссылки.
    """
    texts = get_texts(language)
    buttons = []

    if is_ios_device_type(device_type):
        # Incy выпилили из RU App Store — на Apple-платформах снова Happ.
        # buttons.append([
        #     InlineKeyboardButton(
        #         text=texts.t("ONBOARDING_DOWNLOAD_INCY_IOS", "🍎 Скачать Incy"),
        #         url=settings.get_incy_download_link(),
        #     ),
        # ])
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("CONNECT_DOWNLOAD_HAPP_IOS_BUTTON", "🍎 Скачать Happ"),
                url=HAPP_APP_DOWNLOAD_LINK_IOS,
            ),
        ])
    elif device_type == "android":
        leto_android_url = (
            build_personal_play_link(settings.LETO_APP_DOWNLOAD_LINK_ANDROID, telegram_id, bind_code)
            if current_brand().has_own_app
            else None
        )
        if leto_android_url:
            buttons.append([
                InlineKeyboardButton(
                    text=texts.t("ONBOARDING_DOWNLOAD_LETO_ANDROID", "☀️ Скачать {project_name} App"),
                    url=leto_android_url,
                ),
            ])
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("ONBOARDING_DOWNLOAD_HAPP_ANDROID", "🤖 Скачать Happ"),
                url=HAPP_ANDROID_PLAY_URL,
            ),
        ])
    elif device_type == "windows":
        leto_windows_url = (settings.LETO_APP_DOWNLOAD_LINK_WINDOWS or "").strip()
        if leto_windows_url:
            buttons.append([
                InlineKeyboardButton(
                    text=texts.t("ONBOARDING_DOWNLOAD_LETO_WINDOWS", "☀️ Скачать Leto App"),
                    url=leto_windows_url,
                ),
            ])
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("ONBOARDING_DOWNLOAD_HAPP_WINDOWS", "💻 Скачать Happ"),
                url=HAPP_WINDOWS_DOWNLOAD_URL,
            ),
        ])

    if device_type != "android":
        # Incy выпилили из RU App Store — на Apple-платформах снова Happ.
        # if is_ios_device_type(device_type):
        #     redirect_link = get_incy_button_url(raw_subscription_link or subscription_link)
        # else:
        redirect_link = get_happ_cryptolink_redirect_link(subscription_link)
        if redirect_link:
            buttons.append([InlineKeyboardButton(
                text=texts.t("ONBOARDING_OPEN_HAPP_BUTTON", "🚀 Подключиться"),
                url=redirect_link,
            )])
        buttons.append([
            InlineKeyboardButton(
                text=texts.t("ONBOARDING_MANUAL_LINK_BUTTON", "🔗 Ручное подключение"),
                callback_data="onboarding_manual_link",
            ),
        ])
    buttons.append([
        InlineKeyboardButton(
            text=texts.t("BACK", "⬅️ Назад"),
            callback_data="onboarding_connect_free",
        ),
    ])

    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_onboarding_connected_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    """
    Shown after user clicks Подключиться and deep link is sent.
    """
    texts = get_texts(language)
    support_url = settings.get_support_contact_url()
    rows = [
        [InlineKeyboardButton(
            text=texts.t("ONBOARDING_CONNECTED_BUTTON", "✅ Я подключился"),
            callback_data="main_menu",
        )],
        [InlineKeyboardButton(
            text=texts.t("ONBOARDING_MANUAL_LINK_BUTTON", "🔗 Ручное подключение"),
            callback_data="onboarding_manual_link",
        )],
    ]
    if support_url:
        rows.append([InlineKeyboardButton(text=texts.t("ONBOARDING_SUPPORT_BUTTON", "💬 Поддержка"), url=support_url)])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def get_connection_keyboard(happ_link_shown: bool = False, show_link_toggle: bool = True, subscription=None, language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    """
    Экран 4: Экран подключения
    """
    texts = get_texts(language)
    buttons = []
    
    # Add "Connect" button if user has active subscription
    if subscription:
        subscription_link = get_display_subscription_link(subscription)
        if subscription_link:
            buttons.append([InlineKeyboardButton(
                text=texts.t("CONNECT_BUTTON", "🔗 Подключиться"),
                callback_data="open_subscription_link"
            )])
    
    # App download buttons (OS names stay as-is, no translation needed)
    buttons.extend([
        [
            # Incy выпилили из RU App Store.
            # InlineKeyboardButton(text="🍎 iOS (Incy)", url=settings.get_incy_download_link())
            InlineKeyboardButton(text="🍎 iOS (Happ)", url=HAPP_APP_DOWNLOAD_LINK_IOS)
        ],
        [
            InlineKeyboardButton(text="🤖 Android", url="https://play.google.com/store/apps/details?id=com.happproxy&hl=ru"),
            InlineKeyboardButton(text="💻 Windows", url="https://github.com/Happ-proxy/happ-desktop/releases/latest/download/setup-Happ.x64.exe")
        ]
    ])
    
    if show_link_toggle:
        if happ_link_shown:
            buttons.append([InlineKeyboardButton(text=texts.t("HIDE_LINK_BUTTON", "🙈 Скрыть ссылку"), callback_data="hide_link_howto")])
        else:
            buttons.append([InlineKeyboardButton(text=texts.t("SHOW_LINK_BUTTON", "🔗 Показать ссылку"), callback_data="show_link_howto")])
        
    buttons.append([InlineKeyboardButton(text=texts.t("VIDEO_INSTRUCTION_BUTTON", "🎥 Видео инструкция"), url="https://t.me/+ua95WK9beKZkNDAy")])
    buttons.append([InlineKeyboardButton(text=texts.t("MAIN_MENU_BUTTON", "⬅️Назад"), callback_data="main_menu")])
    
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_subscription_menu_keyboard(
    language: str = DEFAULT_LANGUAGE,
    balance_kopeks: int = 0,
    autopay_enabled: bool = False,
    username: Optional[str] = None,
    dedicated_ip_button: Optional[InlineKeyboardButton] = None,
) -> InlineKeyboardMarkup:
    """
    Экран 5: Меню подписки

    has_plan=True — тарифный пользователь (App/Solo/Plus/Pro). Лимит устройств
    задан тарифом, поэтому кнопку «Устройства» прячем.
    """
    texts = get_texts(language)

    balance_button_text = texts.t(
        "SUBSCRIPTION_MENU_BALANCE_BUTTON",
        "💰 Баланс: {balance}  →",
    ).format(balance=texts.format_price(balance_kopeks))

    # Автопродление временно скрыто из меню управления подпиской.
    # if autopay_enabled:
    #     autopay_button_text = texts.t(
    #         "SUBSCRIPTION_MENU_AUTOPAY_ON_BUTTON",
    #         "🔄 Автопродление: включено",
    #     )
    # else:
    #     autopay_button_text = texts.t(
    #         "SUBSCRIPTION_MENU_AUTOPAY_OFF_BUTTON",
    #         "🔄 Автопродление: выключено",
    #     )

    extend_button = InlineKeyboardButton(
        text=texts.t("SUB_ADD_DAYS_SHORT_BUTTON", "➕ Продлить подписку"),
        callback_data="sub_add_days",
        style=ButtonStyle.SUCCESS,
    )

    buttons = [[extend_button]]
    if dedicated_ip_button is not None:
        # «🔒 Выделенный IP» / «🔒 Мой IP» — между «Продлить» и «Баланс».
        buttons.append([dedicated_ip_button])
    buttons.extend([
        [InlineKeyboardButton(text=balance_button_text, callback_data="balance_topup")],
        # [InlineKeyboardButton(text=autopay_button_text, callback_data="subscription_autopay")],
    ])
    if can_use_platega_subscription(username):
        buttons.append(
            [
                InlineKeyboardButton(
                    text=texts.t("PLATEGA_AUTOPAY_MENU_BUTTON", "🔄 Автоплатеж"),
                    callback_data="subscription_platega_autopay",
                )
            ]
        )
    buttons.append([
        InlineKeyboardButton(
            text=texts.t("RENEW_CHANGE_TARIFF", "🔀 Сменить тариф"),
            callback_data="subscription_change_tariff",
        )
    ])

    buttons.append(
        [InlineKeyboardButton(text=texts.t("MAIN_MENU_BUTTON", "⬅️Назад"), callback_data="main_menu")]
    )
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_platega_autopay_keyboard(
    language: str = DEFAULT_LANGUAGE,
    has_active_subscription: bool = False,
    can_connect: bool = True,
    onepayment_binding_active: bool = False,
) -> InlineKeyboardMarkup:
    """Меню «Автоплатеж»: рекуррент Platega (пополнение) и СБП-привязка 1Payment
    (автопродление подписки). У последней своя кнопка отключения."""
    texts = get_texts(language)
    onepayment_rows: list[list[InlineKeyboardButton]] = []
    if onepayment_binding_active:
        onepayment_rows.append(
            [
                InlineKeyboardButton(
                    text=texts.t(
                        "ONEPAYMENT_AUTOPAY_CANCEL_BUTTON",
                        "❌ Отключить автоплатёж СБП",
                    ),
                    callback_data="subscription_onepayment_autopay_cancel",
                )
            ]
        )
    if not has_active_subscription and not can_connect:
        return InlineKeyboardMarkup(
            inline_keyboard=[
                *onepayment_rows,
                [InlineKeyboardButton(text=texts.BACK, callback_data="subscription")],
            ]
        )
    action_button = InlineKeyboardButton(
        text=texts.t(
            "PLATEGA_AUTOPAY_CANCEL_BUTTON",
            "Отменить автоплатеж",
        )
        if has_active_subscription
        else texts.t(
            "PLATEGA_AUTOPAY_CONNECT_BUTTON",
            "➕ Подключить автоплатеж",
        ),
        callback_data="subscription_platega_autopay_cancel"
        if has_active_subscription
        else "subscription_platega_autopay_connect",
    )
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [action_button],
            *onepayment_rows,
            [InlineKeyboardButton(text=texts.BACK, callback_data="subscription")],
        ]
    )

def get_topup_keyboard(
    prices: dict,
    language: str = DEFAULT_LANGUAGE,
) -> InlineKeyboardMarkup:
    """Меню продления подписки с динамическими подписями кнопок.

    prices: {days: price_kopeks} — цены уже посчитаны caller-ом с учётом
    реальных параметров подписки и скидок пользователя.
    """
    texts = get_texts(language)
    buttons = []
    for days, price_kopeks in prices.items():
        period_label = format_period_description(days, language)
        price_label = texts.format_price(price_kopeks)
        buttons.append([
            InlineKeyboardButton(
                text=f"{period_label} – {price_label}",
                callback_data=f"topup_days:{days}",
            )
        ])
    buttons.append([
        InlineKeyboardButton(text=texts.t("BACK_BUTTON", "⬅️Назад"), callback_data="subscription"),
    ])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_sub_devices_menu_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    texts = get_texts(language)
    buttons = [
        [InlineKeyboardButton(
            text=texts.t("SUB_CHANGE_DEVICES_COUNT_BUTTON", "🔢 Изменить количество"),
            callback_data="sub_change_devices_count",
        )],
        [InlineKeyboardButton(
            text=texts.t("SUB_RESET_DEVICES_BUTTON", "🔄 Сбросить устройства"),
            callback_data="sub_reset_devices",
        )],
        [InlineKeyboardButton(text=texts.BACK, callback_data="subscription")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=buttons)


def get_device_selection_keyboard(
    current_selected: int = 1,
    back_callback: str = "subscription",
    language: str = DEFAULT_LANGUAGE,
    current_device_limit: Optional[int] = None,
    subscription_end_date: Optional[datetime] = None,
    discount_percent: int = 0,
) -> InlineKeyboardMarkup:
    """
    Экран 7: Выбор устройств
    """
    texts = get_texts(language)
    baseline = current_device_limit if current_device_limit is not None else current_selected
    current_chargeable = max(0, baseline - settings.DEFAULT_DEVICE_LIMIT)

    buttons = []
    row = []
    for i in range(1, 11):
        if i == current_selected:
            text = f"✅ {i} (вкл.)"
        else:
            price_suffix = ""
            if i > baseline and subscription_end_date is not None:
                new_chargeable = max(0, i - settings.DEFAULT_DEVICE_LIMIT)
                chargeable = new_chargeable - current_chargeable
                if chargeable > 0:
                    per_month = chargeable * settings.PRICE_PER_DEVICE
                    discounted_per_month, _ = apply_percentage_discount(per_month, discount_percent)
                    price, months = calculate_prorated_price(discounted_per_month, subscription_end_date)
                    if price > 0:
                        months_text = f" за {months} мес" if months > 1 else ""
                        price_suffix = f" (+{texts.format_price(price)}{months_text})"
            text = f"⚪ {i}{price_suffix}"

        row.append(InlineKeyboardButton(text=text, callback_data=f"select_device:{i}"))

        if len(row) == 2:
            buttons.append(row)
            row = []

    if row:
        buttons.append(row)

    buttons.append([InlineKeyboardButton(text=texts.t("NEXT_BUTTON", "Далее ➡️"), callback_data="device_selection_confirm")])
    buttons.append([InlineKeyboardButton(text=texts.BACK, callback_data=back_callback)])

    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_simple_payment_methods_keyboard(days: int = 0, amount_rub: float = 0, back_callback: str = "topup", language: str = DEFAULT_LANGUAGE, balance_kopeks: int = 0, price_kopeks: int = 0) -> InlineKeyboardMarkup:
    """
    Экран 8: Методы оплаты (упрощенная версия для новых меню)
    Динамически показывает только доступные методы оплаты
    """
    from app.config import settings
    texts = get_texts(language)

    buttons = []

    # Helper function to build callback data
    def _build_callback(method: str) -> str:
        if days > 0:
            return f"pay:{method}:{days}"
        else:
            return f"pay_amount:{method}:{amount_rub}"

    # Оплата с баланса (если достаточно средств)
    if balance_kopeks >= price_kopeks > 0:
        balance_rub = balance_kopeks / 100
        buttons.append([InlineKeyboardButton(
            text=f"💰 Оплатить с баланса ({balance_rub:.0f}₽)",
            callback_data=_build_callback("balance")
        )])

    # Единая кнопка роутера: конкретный шлюз выбирается при создании счёта.
    auto_amount_kopeks = price_kopeks if price_kopeks > 0 else int(round(amount_rub * 100))
    auto_route = _auto_route_available(auto_amount_kopeks, "simple_pay")
    if auto_route:
        buttons.append(
            [_build_auto_pay_button(auto_amount_kopeks, language, _build_callback("auto"))]
        )

    # Telegram Stars
    if settings.TELEGRAM_STARS_ENABLED:
        buttons.append([InlineKeyboardButton(text="⭐️ Telegram Stars", callback_data=_build_callback("stars"))])
    
    # YooKassa (SBP or Card)
    if settings.is_yookassa_enabled() and not auto_route:
        if settings.YOOKASSA_SBP_ENABLED:
            buttons.append([InlineKeyboardButton(text="🏦 СБП (YooKassa)", callback_data=_build_callback("yookassa_sbp"))])
        buttons.append([InlineKeyboardButton(text="💳 Карта (YooKassa)", callback_data=_build_callback("yookassa"))])
    
    # Platega
    if (
        settings.is_platega_enabled()
        and settings.get_platega_active_methods()
        and not settings.is_platega_universal_enabled()
        and not auto_route
    ):
        platega_name = settings.get_platega_display_name()
        buttons.append([InlineKeyboardButton(text="💳 СБП/Банковская карта", callback_data=_build_callback("platega"))])

    if settings.is_platega_universal_enabled() and not auto_route:
        buttons.append([InlineKeyboardButton(
            text=texts.t("PAYMENT_PLATEGA_UNIVERSAL", "💳 Карта / СБП / Крипто"),
            callback_data=_build_callback("platega_universal"),
        )])

    # PayPalych (pal24)
    if settings.is_pal24_enabled():
        buttons.append([InlineKeyboardButton(text="🏦 СБП (PayPalych)", callback_data=_build_callback("pal24"))])
    
    # WATA
    if settings.is_wata_enabled() and not auto_route:
        buttons.append([InlineKeyboardButton(text="💳 Карта (WATA)", callback_data=_build_callback("wata"))])
    
    # Mulenpay
    if settings.is_mulenpay_enabled():
        mulenpay_name = settings.get_mulenpay_display_name()
        buttons.append([InlineKeyboardButton(text=f"💳 {mulenpay_name}", callback_data=_build_callback("mulenpay"))])
    
    # Heleket
    if settings.is_heleket_enabled():
        buttons.append([InlineKeyboardButton(text="🪙 Heleket", callback_data=_build_callback("heleket"))])
    
    # CloudPayments
    if settings.is_cloudpayments_enabled():
        buttons.append([InlineKeyboardButton(text="💳 CloudPayments", callback_data=_build_callback("cloudpayments"))])
    
    # Tribute
    if settings.TRIBUTE_ENABLED:
        buttons.append([InlineKeyboardButton(text="💳 Tribute", callback_data=_build_callback("tribute"))])
    
    # If no payment methods available
    if not buttons:
        buttons.append([InlineKeyboardButton(text=texts.t("PAYMENT_UNAVAILABLE", "⚠️ Способы оплаты временно недоступны"), callback_data="payment_methods_unavailable")])
    
    # Add back button
    buttons.append([InlineKeyboardButton(text=texts.BACK, callback_data=back_callback)])
    return InlineKeyboardMarkup(inline_keyboard=buttons)

def get_profile_keyboard(
    language: str = DEFAULT_LANGUAGE,
    balance_kopeks: int = 0,
    has_subscription: bool = False,
) -> InlineKeyboardMarkup:
    """
    Экран 9: Профиль пользователя
    """
    texts = get_texts(language)
    rows = [
        [InlineKeyboardButton(text=texts.t("MENU_PROMOCODE", "🎫 Ввести промокод"), callback_data="profile_promo")],
        [InlineKeyboardButton(text=texts.t("MENU_LANGUAGE", "🌐 Язык/Language"), callback_data="profile_language")],
        [InlineKeyboardButton(text=texts.t("MENU_INFO", "ℹ️ Инфо"), callback_data="menu_info")],
        [InlineKeyboardButton(text=texts.t("MAIN_MENU_BUTTON", "⬅️Назад"), callback_data="main_menu")],
    ]
    return InlineKeyboardMarkup(inline_keyboard=rows)

def get_referral_keyboard(
    referral_link: str,
    invite_text: str = "",
    language: str = DEFAULT_LANGUAGE,
    show_rewards_shop: bool = False,
) -> InlineKeyboardMarkup:
    """
    Экран 10: Пригласить друзей
    """
    texts = get_texts(language)
    url = f"tg://msg_url?url={quote(referral_link, safe='')}"
    if invite_text:
        url += f"&text={quote(invite_text, safe='')}"

    rows = [
        [InlineKeyboardButton(text=texts.t("SHARE_REFERRAL_BUTTON", "📤 Поделиться ссылкой"), url=url)],
        [InlineKeyboardButton(
            text=texts.t("COPY_REFERRAL_BUTTON", "📋 Скопировать ссылку"),
            copy_text=CopyTextButton(text=referral_link),
        )],
    ]
    if show_rewards_shop:
        rows.append([InlineKeyboardButton(text=texts.t("RAYS_SHOP_BUTTON", "🎁 Магазин наград"), callback_data="rays_shop")])
    rows.append([InlineKeyboardButton(text=texts.t("REFERRAL_TO_PROFILE_BUTTON", "👤 В Профиль"), callback_data="profile")])
    rows.append([InlineKeyboardButton(text=texts.t("MAIN_MENU_BUTTON", "⬅️Назад"), callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)

def get_balance_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    """
    Экран 11: Баланс
    """
    texts = get_texts(language)
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text=texts.t("BALANCE_HISTORY_BUTTON", "📜 История покупок"), callback_data="purchases_history")],
        [InlineKeyboardButton(text=texts.t("BALANCE_TOPUP_BUTTON", "💰 Пополнить"), callback_data="topup")],
        [InlineKeyboardButton(text=texts.BACK, callback_data="profile")],
        [InlineKeyboardButton(text=texts.t("MAIN_MENU_BUTTON", "⬅️Назад"), callback_data="main_menu")]
    ])

def get_support_keyboard(language: str = DEFAULT_LANGUAGE) -> InlineKeyboardMarkup:
    """
    Экран 12: Поддержка
    """
    texts = get_texts(language)
    support_url = settings.get_support_contact_url()
    rows = []
    if support_url:
        rows.append([InlineKeyboardButton(text=texts.t("CONTACT_SUPPORT_BUTTON", "💬 Написать в поддержку"), url=support_url)])
    rows.append([InlineKeyboardButton(text=texts.t("MAIN_MENU_BUTTON", "⬅️Назад"), callback_data="main_menu")])
    return InlineKeyboardMarkup(inline_keyboard=rows)
