"""Чёрная пятница для юзеров приложения и сайта (по емейлу), до 23:59 МСК 01.12.2026.

Сегмент: юзеры без Telegram (пришли по емейлу через приложение или сайт) из
когорты `new`. Им вместо цен `new` отдаётся ценовая схема EMAIL_SALE_SCHEME
(год −40%, два года −50%, остальные периоды — как у `new`). Подмена идёт в
`resolve_pricing_cohort`, поэтому её видят кабинет, ручки цен для приложения и
автопокупка после оплаты счёта. После EMAIL_SALE_UNTIL всё возвращается само:
счёт, выставленный по акции и оплаченный позже, тариф не купит — деньги
останутся на балансе.
"""

from __future__ import annotations

from datetime import datetime
from typing import Optional

from app.config import settings
from app.services.cyber_monday_service import _parse_utc


def is_running(now: Optional[datetime] = None) -> bool:
    """Акция идёт: задана схема и сейчас раньше EMAIL_SALE_UNTIL (naive = UTC)."""
    if not (getattr(settings, "EMAIL_SALE_SCHEME", None) or "").strip():
        return False
    until = _parse_utc(getattr(settings, "EMAIL_SALE_UNTIL", None))
    if until is None:
        return False
    now = now or datetime.utcnow()
    start = _parse_utc(getattr(settings, "EMAIL_SALE_FROM", None))
    if start is not None and now < start:
        return False
    return now < until


def in_segment(user) -> bool:
    return (
        user is not None
        and getattr(user, "telegram_id", None) is None
        and bool(getattr(user, "email", None))
    )


def scheme_cohort(now: Optional[datetime] = None) -> Optional[str]:
    """Когорта акционной схемы, пока акция идёт и схема загружена, иначе None."""
    if not is_running(now):
        return None
    from app.services import price_scheme_service as schemes

    name = settings.EMAIL_SALE_SCHEME.strip().lower()
    for snapshot in schemes._schemes.values():
        if snapshot.name.lower() == name:
            return schemes.scheme_cohort(snapshot.id)
    return None


def cohort_for(user, base_cohort: str, now: Optional[datetime] = None) -> Optional[str]:
    """Акционная когорта для юзера из сегмента с базовой когортой `new`."""
    if base_cohort != "new" or not in_segment(user):
        return None
    return scheme_cohort(now)
