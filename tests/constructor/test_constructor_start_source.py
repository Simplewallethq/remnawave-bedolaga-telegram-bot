"""Метки /start конструктора: откуда пришёл пользователь (продвижение в Leto)."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.constructor import service
from app.database.models import ConstructorStartSource
from app.keyboards.inline import get_referral_keyboard

from .conftest import needs_sqlite


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/start leto_ref", "leto_ref"),
        ("/start  leto-notify ", "leto-notify"),
        ("/start", None),
        ("/start bad label", None),
        ("/start " + "x" * 65, None),
        ("hello leto_ref", None),
        (None, None),
    ],
)
def test_start_source_parsing(text, expected):
    assert service.start_source(text) == expected


@pytest.mark.anyio
@needs_sqlite
async def test_start_source_is_counted_per_user_and_label(db):
    await service.record_start_source(db, 42, "leto_ref")
    await service.record_start_source(db, 42, "leto_ref")
    await service.record_start_source(db, 42, "leto_mail")
    await service.record_start_source(db, 43, "leto_ref")

    rows = (await db.scalars(select(ConstructorStartSource).order_by(ConstructorStartSource.id))).all()
    assert [(row.telegram_id, row.source, row.starts) for row in rows] == [
        (42, "leto_ref", 2),
        (42, "leto_mail", 1),
        (43, "leto_ref", 1),
    ]
    assert rows[0].last_at >= rows[0].first_at


def test_referral_keyboard_puts_constructor_above_rewards_shop():
    url = "https://t.me/VPNConstructorApp?start=leto_ref"
    rows = get_referral_keyboard("https://t.me/bot?start=x", show_rewards_shop=True, constructor_url=url).inline_keyboard
    texts = [row[0].text for row in rows]
    constructor = next(i for i, row in enumerate(rows) if row[0].url == url)
    assert texts[constructor].startswith("🚀 Свой VPN-бот — ")
    assert texts[constructor + 1] == "🎁 Магазин наград"

    plain = get_referral_keyboard("https://t.me/bot?start=x", show_rewards_shop=True).inline_keyboard
    assert all(row[0].url != url for row in plain)
