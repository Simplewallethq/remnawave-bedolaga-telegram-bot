"""Куда платёжная страница возвращает пользователя после оплаты.

Ссылки возврата в настройках шлюзов (`PLATEGA_RETURN_URL`,
`WATA_SUCCESS_REDIRECT_URL` и т. п.) ведут в основной бот. Пользователь
зеркала или копикета, вернувшись по такой ссылке, попадал в основной бот,
получал там новый аккаунт с триалом и потом платил уже в нём, думая, что
продлевает подписку у себя. Поэтому счёт, выставленный не основным ботом,
возвращает в бот, который его выставил.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Mapping, Optional

from app.branding.context import current_bot_id
from app.utils.bot_registry import get_bot_instance, is_primary_bot

logger = logging.getLogger(__name__)

_GET_ME_TIMEOUT_SECONDS = 5


def invoice_bot_id(metadata: Optional[Mapping[str, Any]]) -> Optional[int]:
    """Бот, выставляющий счёт: из роутера, иначе отвечающий бот апдейта."""
    router_meta = (metadata or {}).get("payment_router") or {}
    bot_id = router_meta.get("bot_id")
    if bot_id is None:
        bot_id = current_bot_id()
    return bot_id


async def invoice_bot_return_url(bot_id: Optional[int]) -> Optional[str]:
    """`https://t.me/<бот>` для счёта зеркала или копикета.

    None для основного бота и когда бот неизвестен: тогда остаётся ссылка
    из настроек шлюза.
    """
    if bot_id is None or is_primary_bot(bot_id):
        return None
    bot = get_bot_instance(bot_id)
    if bot is None:
        return None
    try:
        # aiogram кэширует ответ get_me в экземпляре бота.
        me = await asyncio.wait_for(bot.me(), timeout=_GET_ME_TIMEOUT_SECONDS)
    except Exception as error:  # сеть или Telegram: не мешаем выставить счёт
        logger.warning("Не удалось узнать username бота %s для return_url: %s", bot_id, error)
        return None
    username = getattr(me, "username", None)
    if not username:
        return None
    return f"https://t.me/{username}"
