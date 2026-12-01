"""Smerch Integration API: HMAC v2 и проверка исходных байтов webhook."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from typing import Any, Mapping
from urllib.parse import quote, urlsplit

import aiohttp

from app.config import settings


class SmerchAPIError(RuntimeError):
    pass


class SmerchService:
    def __init__(
        self, *, api_key: str | None = None, webhook_secret: str | None = None
    ):
        self.api_key = api_key if api_key is not None else settings.SMERCH_API_KEY
        self.webhook_secret = (
            webhook_secret
            if webhook_secret is not None
            else settings.SMERCH_WEBHOOK_SECRET
        )
        self.base_url = settings.SMERCH_BASE_URL.rstrip("/")

    def request_headers(
        self,
        method: str,
        path: str,
        body: bytes,
        *,
        timestamp: str | None = None,
        request_id: str | None = None,
    ) -> dict[str, str]:
        if not self.api_key:
            raise SmerchAPIError("Smerch API key не настроен")
        timestamp = timestamp or str(int(time.time()))
        request_id = request_id or str(uuid.uuid4())
        canonical = "\n".join(
            (
                method.upper(),
                path,
                "",
                request_id,
                timestamp,
                hashlib.sha256(body).hexdigest(),
            )
        )
        return {
            "X-Api-Key": self.api_key,
            "X-Timestamp": timestamp,
            "X-Smerch-Request-Id": request_id,
            "X-Signature-Version": "v2",
            "X-Signature": hmac.new(
                self.api_key.encode(), canonical.encode(), hashlib.sha256
            ).hexdigest(),
            "Content-Type": "application/json",
            "Accept": "application/json",
        }

    def verify_webhook(self, body: bytes, headers: Mapping[str, str]) -> bool:
        # На повторной доставке timestamp может быть временем исходного события.
        # Дедупликация зачисления транзакционная; статус дополнительно сверяется GET.
        values = {key.lower(): value for key, value in headers.items()}
        event_id = values.get("x-webhook-id", "")
        timestamp = values.get("x-webhook-timestamp", "")
        version = values.get("x-webhook-version", "")
        signature = values.get("x-webhook-signature", "")
        if not self.webhook_secret or not all(
            (event_id, timestamp, version, signature)
        ):
            return False
        if not timestamp.isdigit():
            return False
        canonical = "\n".join(
            (version, event_id, timestamp, hashlib.sha256(body).hexdigest())
        )
        expected = hmac.new(
            self.webhook_secret.encode(), canonical.encode(), hashlib.sha256
        ).hexdigest()
        return hmac.compare_digest(expected, signature)

    async def _request(
        self, method: str, endpoint: str, payload: dict | None = None
    ) -> dict[str, Any]:
        url = self.base_url + endpoint
        body = (
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
            if payload is not None
            else b""
        )
        headers = self.request_headers(method, urlsplit(url).path, body)
        try:
            async with aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=settings.SMERCH_REQUEST_TIMEOUT)
            ) as session:
                async with session.request(
                    method,
                    url,
                    data=body if payload is not None else None,
                    headers=headers,
                    allow_redirects=False,
                ) as response:
                    # Не сохраняем тело ошибок: провайдер может отразить ключ/персональные данные.
                    if response.status >= 300:
                        raise SmerchAPIError(
                            f"Smerch {method} {endpoint}: HTTP {response.status}"
                        )
                    data = await response.json()
        except (aiohttp.ClientError, TimeoutError, ValueError) as exc:
            raise SmerchAPIError(
                f"Smerch {method} {endpoint}: {type(exc).__name__}"
            ) from exc
        if not isinstance(data, dict):
            raise SmerchAPIError("Smerch: ответ должен быть объектом")
        return data

    async def create_invoice(
        self,
        *,
        amount_kopeks: int,
        order_id: str,
        user_id: str,
        description: str,
        return_url: str | None = None,
    ) -> dict:
        payload = {
            "amount": int(amount_kopeks),
            "currency": "RUB",
            "payment_method": "sbp",
            "external_id": order_id,
            "description": description,
            "metadata": {"userId": user_id},
        }
        callback_url = settings.get_smerch_webhook_url()
        if callback_url:
            payload["callback_url"] = callback_url
        if return_url:
            payload.update(success_url=return_url, fail_url=return_url)
        return await self._request("POST", "/integration/transactions", payload)

    async def get_invoice_status(self, invoice_id: str) -> dict:
        return await self._request(
            "GET", "/integration/transactions/" + quote(invoice_id, safe="")
        )
