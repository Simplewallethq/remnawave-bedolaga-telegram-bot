"""Резервный пароль личного кабинета.

Основной вход — Яндекс ID (и другие внешние аккаунты). Если провайдер нас
заблокирует, включается запасной вход «почта + пароль»
(CABINET_PASSWORD_LOGIN_ENABLED). Поэтому после входа через внешний аккаунт
кабинет просит задать пароль.

Пароль хранится дважды:
- bcrypt-хэш в users.password_hash — для входа;
- зашифрованная копия (Fernet) в users.password_escrow — чтобы поддержка могла
  восстановить доступ тем, кто забыл пароль, но помнит его примерно. Наружу
  отдаётся только процент сходства, сам пароль не показывается никому.
"""

from __future__ import annotations

import base64
import hashlib
import logging
import secrets
import unicodedata
from datetime import datetime
from difflib import SequenceMatcher
from typing import Any, Dict, Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.models import User
from app.utils.passwords import hash_password

logger = logging.getLogger(__name__)

MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 72  # предел bcrypt
# С какого сходства поддержка считает пароль «названным примерно».
SIMILARITY_THRESHOLD = 75
# Логин для резервного входа тем, у кого нет почты (Яндекс-аккаунт по телефону):
# постоянный номер аккаунта, в отличие от ID подписки он не меняется.
LOGIN_PREFIX = "leto"


class PasswordError(Exception):
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def _fernet() -> Fernet:
    raw = (settings.CABINET_PASSWORD_ESCROW_KEY or "").strip()
    if raw:
        try:
            return Fernet(raw.encode())
        except (ValueError, TypeError):
            # Не Fernet-ключ, а произвольная строка — выводим ключ из неё.
            pass
    else:
        raw = f"password-escrow:{settings.get_cabinet_jwt_secret()}"
    key = base64.urlsafe_b64encode(hashlib.sha256(raw.encode()).digest())
    return Fernet(key)


def validate_new_password(password: str) -> str:
    if not isinstance(password, str):
        raise PasswordError("password_invalid")
    if password != password.strip():
        raise PasswordError("password_spaces")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordError("password_too_short")
    if len(password.encode("utf-8")) > MAX_PASSWORD_LENGTH:
        raise PasswordError("password_too_long")
    return password


def login_for(user: User) -> str:
    """Логин резервного входа: почта, а если её нет — leto<номер аккаунта>."""
    return user.email or f"{LOGIN_PREFIX}{user.id}"


def parse_login_id(login: str) -> Optional[int]:
    """leto561093 / leto-561093 / 561093 → 561093; почта и прочее → None."""
    value = (login or "").strip().lower()
    if value.startswith(LOGIN_PREFIX):
        value = value[len(LOGIN_PREFIX):].lstrip("-_ ")
    return int(value) if value.isdigit() and len(value) <= 12 else None


async def find_user_by_login(db: AsyncSession, login: str) -> Optional[User]:
    from app.database.crud.user import get_user_by_email, get_user_by_id

    login = (login or "").strip()
    if "@" in login:
        return await get_user_by_email(db, login.lower())
    user_id = parse_login_id(login)
    return await get_user_by_id(db, user_id) if user_id is not None else None


async def set_password(db: AsyncSession, user: User, password: str) -> None:
    password = validate_new_password(password)
    user.password_hash = hash_password(password)
    user.password_escrow = _fernet().encrypt(password.encode("utf-8")).decode()
    user.password_set_at = datetime.utcnow()
    await db.commit()
    logger.info("Пользователь %s задал резервный пароль кабинета", user.id)


async def set_temporary_password(db: AsyncSession, user: User) -> str:
    """Для поддержки: временный пароль после проверки личности."""
    temporary = secrets.token_urlsafe(9)
    await set_password(db, user, temporary)
    return temporary


def has_password(user: User) -> bool:
    return bool(user.password_set_at)


def _normalize(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip()


def _levenshtein(a: str, b: str) -> int:
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(
                previous[j] + 1,
                current[j - 1] + 1,
                previous[j - 1] + (ca != cb),
            ))
        previous = current
    return previous[-1]


def similarity(guess: str, actual: str) -> int:
    """Сходство 0–100: лучшее из посимвольного и «по кускам», без учёта регистра."""
    g, a = _normalize(guess), _normalize(actual)
    if not g or not a:
        return 0
    best = 0.0
    for x, y in ((g, a), (g.lower(), a.lower())):
        edit = 1 - _levenshtein(x, y) / max(len(x), len(y))
        blocks = SequenceMatcher(None, x, y).ratio()
        best = max(best, edit, blocks)
    return int(round(best * 100))


def check_guess(user: User, guess: str) -> Dict[str, Any]:
    """Ответ для поддержки: совпадение и сходство, без самого пароля."""
    if not user.password_set_at or not user.password_escrow:
        return {"passwordSet": False, "available": False}
    try:
        actual = _fernet().decrypt(user.password_escrow.encode()).decode("utf-8")
    except (InvalidToken, ValueError):
        logger.error("Не удалось расшифровать копию пароля user %s: сменился ключ?", user.id)
        return {"passwordSet": True, "available": False}

    score = similarity(guess or "", actual)
    return {
        "passwordSet": True,
        "available": True,
        "exact": (guess or "") == actual,
        "similarity": score,
        "threshold": SIMILARITY_THRESHOLD,
        "likelyOwner": score >= SIMILARITY_THRESHOLD,
        "lengthDiff": abs(len(_normalize(guess or "")) - len(actual)),
        "passwordSetAt": user.password_set_at.isoformat() if user.password_set_at else None,
    }
