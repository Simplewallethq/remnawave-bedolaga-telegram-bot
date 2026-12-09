"""Продвижение бота-конструктора (@VPNConstructorApp) в Leto.

Показывается только в Leto — основном боте и его зеркалах (`is_copycat=false`):
у копикетов свой бренд, звать их пользователей в конструктор нельзя.
Включается CONSTRUCTOR_PROMO_ENABLED.

Каждое место ведёт в конструктор со своей меткой (`?start=<метка>`), её
конструктор пишет в constructor_start_sources вместе с Telegram ID:

- leto_ref — экран реферальной программы;
- leto_notify — уведомление о реферальном доходе;
- leto_mail — авто-рассылка платящим;
- leto_free — авто-рассылка бесплатникам.
"""

from __future__ import annotations

from typing import Optional

from app.config import settings

SOURCE_REFERRAL_SCREEN = "leto_ref"
SOURCE_REFERRAL_NOTIFY = "leto_notify"
SOURCE_PAID_MAILING = "leto_mail"
SOURCE_FREE_MAILING = "leto_free"


def constructor_username() -> Optional[str]:
    from app.constructor import constructor_runtime

    username = constructor_runtime.username or (settings.CONSTRUCTOR_PROMO_BOT_USERNAME or "").strip()
    return username.lstrip("@") or None


def is_enabled() -> bool:
    return bool(settings.CONSTRUCTOR_PROMO_ENABLED) and constructor_username() is not None


def is_leto_bot(bot_id: Optional[int], is_copycat: bool) -> bool:
    """Leto — основной бот и зеркала; не копикет и не бот-платформа владельцев."""
    return not is_copycat and not settings.is_owner_platform_bot(bot_id)


def is_shown_in_current_brand() -> bool:
    """Промо включено и бот, в котором его увидят, — Leto."""
    from app.branding.context import current_bot_id, current_brand

    return is_enabled() and is_leto_bot(current_bot_id(), current_brand().is_copycat)


def promo_url(source: str) -> str:
    return f"https://t.me/{constructor_username()}?start={source}"


def owner_percent() -> int:
    """Доля владельца бота в конструкторе — её и обещают тексты промо."""
    return int(settings.OWNER_DEFAULT_REVSHARE_PERCENT)
