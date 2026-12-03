"""Вход в кабинет через бота MAX.

У MAX нет OAuth для сайтов, поэтому вход устроен как у Telegram-бота:
сайт открывает https://max.ru/<бот>?start=cabinet (или cabinet_<реф-код>),
бот получает апдейт bot_started, логинит-или-регистрирует пользователя по его
MAX user_id и присылает кнопку со ссылкой {CABINET_BASE_URL}/app/auth/callback?token=…
Ссылка приходит только самому владельцу аккаунта MAX, поэтому чужую браузерную
сессию так не авторизовать.

Апдейты: webhook (MAX_WEBHOOK_URL, роут /cabinet/auth/max/webhook) или long
polling GET /updates, если вебхук не задан.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Optional, Tuple

import aiohttp

from app.config import settings
from app.database.database import AsyncSessionLocal
from app.database.models import UserStatus
from app.services.cabinet_auth_service import cabinet_auth_service
from app.services.cabinet_oauth_service import (
    PROVIDER_MAX,
    OAuthProfile,
    ensure_remnawave,
    login_or_register,
)

logger = logging.getLogger(__name__)

UPDATE_TYPES = ["bot_started", "message_created"]
WEBHOOK_SECRET_HEADER = "X-Max-Bot-Api-Secret"

LOGIN_TEXT = (
    "Вход в личный кабинет Leto VPN.\n\n"
    "Нажмите кнопку ниже — откроется кабинет, вы уже будете в своём аккаунте. "
    "Не пересылайте эту ссылку: по ней входят без пароля."
)
BLOCKED_TEXT = "Аккаунт заблокирован. Напишите в поддержку, если это ошибка."
UNAVAILABLE_TEXT = "Вход временно недоступен, попробуйте позже."


class MaxApiError(Exception):
    pass


class MaxBotClient:
    def __init__(self, token: str, base_url: str):
        self._headers = {"Authorization": token}
        self._base = base_url.rstrip("/")

    async def _request(
        self, method: str, path: str, *, params=None, json=None, timeout: float = 30
    ) -> Dict[str, Any]:
        url = f"{self._base}{path}"
        client_timeout = aiohttp.ClientTimeout(total=timeout)
        async with aiohttp.ClientSession(timeout=client_timeout) as session:
            async with session.request(
                method, url, params=params, json=json, headers=self._headers
            ) as resp:
                try:
                    data = await resp.json(content_type=None)
                except Exception:
                    data = {"raw": (await resp.text())[:300]}
                if resp.status >= 400:
                    raise MaxApiError(f"{method} {path}: HTTP {resp.status} {data}")
                return data if isinstance(data, dict) else {}

    async def send_link(self, user_id: int, text: str, button_text: str, url: str) -> None:
        body = {
            "text": text,
            "attachments": [{
                "type": "inline_keyboard",
                "payload": {"buttons": [[{"type": "link", "text": button_text, "url": url}]]},
            }],
        }
        await self._request("POST", "/messages", params={"user_id": user_id}, json=body)

    async def send_text(self, user_id: int, text: str) -> None:
        await self._request("POST", "/messages", params={"user_id": user_id}, json={"text": text})

    async def get_updates(self, marker: Optional[int], timeout: int = 30) -> Dict[str, Any]:
        params: Dict[str, Any] = {"timeout": timeout, "types": ",".join(UPDATE_TYPES)}
        if marker is not None:
            params["marker"] = marker
        return await self._request("GET", "/updates", params=params, timeout=timeout + 15)

    async def subscribe(self, url: str, secret: str) -> Dict[str, Any]:
        body: Dict[str, Any] = {"url": url, "update_types": UPDATE_TYPES}
        if secret:
            body["secret"] = secret
        return await self._request("POST", "/subscriptions", json=body)

    async def get_me(self) -> Dict[str, Any]:
        return await self._request("GET", "/me")


def _client() -> MaxBotClient:
    return MaxBotClient(settings.MAX_BOT_TOKEN.strip(), settings.MAX_API_URL)


def split_start_payload(payload: Optional[str]) -> Tuple[bool, Optional[str]]:
    """"cabinet" / "cabinet_<реф-код>" → (это вход, реф-код)."""
    payload = (payload or "").strip()
    if payload == "cabinet":
        return True, None
    if payload.startswith("cabinet_"):
        return True, payload[len("cabinet_"):] or None
    return False, None


def _extract(update: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """(MAX-пользователь, payload) из bot_started или сообщения пользователя."""
    kind = update.get("update_type")
    if kind == "bot_started":
        return update.get("user"), update.get("payload")
    if kind == "message_created":
        message = update.get("message") or {}
        recipient = message.get("recipient") or {}
        # Только личка с ботом: в группах на каждое сообщение не отвечаем.
        if recipient.get("chat_type") not in (None, "dialog"):
            return None, None
        text = ((message.get("body") or {}).get("text") or "").strip()
        payload = None
        if text.startswith("/start"):
            parts = text.split(maxsplit=1)
            payload = parts[1] if len(parts) > 1 else None
        return message.get("sender"), payload
    return None, None


def _profile(max_user: Dict[str, Any]) -> Optional[OAuthProfile]:
    uid = max_user.get("user_id")
    if uid is None or max_user.get("is_bot"):
        return None
    first = max_user.get("first_name") or max_user.get("name") or None
    return OAuthProfile(
        provider=PROVIDER_MAX,
        provider_user_id=str(uid),
        first_name=first,
        last_name=max_user.get("last_name") or None,
        username=max_user.get("username") or None,
    )


async def handle_update(update: Dict[str, Any], client: Optional[MaxBotClient] = None) -> None:
    max_user, payload = _extract(update)
    if not max_user:
        return
    profile = _profile(max_user)
    if profile is None:
        return

    client = client or _client()
    user_id = int(profile.provider_user_id)
    # Любое сообщение боту — тоже запрос входа: повторный переход по deep link
    # в уже начатый чат bot_started может не прислать.
    _, ref = split_start_payload(payload)

    base = (settings.CABINET_BASE_URL or "").strip().rstrip("/")
    if not base:
        logger.error("CABINET_BASE_URL пуст — некуда вести ссылку входа из MAX")
        await client.send_text(user_id, UNAVAILABLE_TEXT)
        return

    async with AsyncSessionLocal() as db:
        try:
            user, created = await login_or_register(db, profile, ref)
            if user.status == UserStatus.BLOCKED.value:
                await client.send_text(user_id, BLOCKED_TEXT)
                return
            if not created:
                await ensure_remnawave(db, user)
            token = cabinet_auth_service.issue_token(user)
        except Exception:
            logger.exception("MAX: не удалось залогинить user_id=%s", user_id)
            await client.send_text(user_id, UNAVAILABLE_TEXT)
            return

    # via/new — для целей Метрики на сайте: способ входа и новый ли аккаунт.
    link = f"{base}/app/auth/callback?token={token}&via={PROVIDER_MAX}&new={1 if created else 0}"
    await client.send_link(user_id, LOGIN_TEXT, "Войти в кабинет", link)
    logger.info("MAX: ссылка входа отправлена user_id=%s (новый: %s)", user_id, created)


async def safe_handle_update(update: Dict[str, Any]) -> None:
    try:
        await handle_update(update)
    except Exception:
        logger.exception("MAX: ошибка обработки апдейта %s", update.get("update_type"))


class MaxBotRunner:
    """Подписка на вебхук при старте или фоновый long polling."""

    def __init__(self) -> None:
        self._task: Optional[asyncio.Task] = None
        self._stopping = asyncio.Event()

    async def start(self) -> None:
        if not settings.is_max_auth_configured():
            return
        client = _client()
        webhook = settings.MAX_WEBHOOK_URL.strip()
        if webhook:
            try:
                await client.subscribe(webhook, settings.MAX_WEBHOOK_SECRET.strip())
                logger.info("MAX: вебхук подписан на %s", webhook)
            except Exception:
                logger.exception("MAX: не удалось подписать вебхук %s", webhook)
            return
        self._stopping.clear()
        self._task = asyncio.create_task(self._poll(client), name="max-bot-polling")
        logger.info("MAX: бот @%s запущен в режиме long polling", settings.MAX_BOT_USERNAME)

    async def stop(self) -> None:
        self._stopping.set()
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except (asyncio.CancelledError, Exception):
                pass
            self._task = None

    async def _poll(self, client: MaxBotClient) -> None:
        marker: Optional[int] = None
        backoff = 1
        while not self._stopping.is_set():
            try:
                data = await client.get_updates(marker)
                backoff = 1
            except asyncio.CancelledError:
                raise
            except Exception as error:
                # Если у бота подписан вебхук, /updates не отдаёт апдейты — видно здесь.
                logger.warning("MAX: ошибка long polling (%s), повтор через %sс", error, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)
                continue
            marker = data.get("marker", marker)
            for update in data.get("updates") or []:
                await safe_handle_update(update)


max_bot_runner = MaxBotRunner()
