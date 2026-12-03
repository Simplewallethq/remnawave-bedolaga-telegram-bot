from datetime import datetime
from types import SimpleNamespace

import pytest

from app.services import cabinet_password_service as passwords


class _FakeDb:
    def __init__(self):
        self.commits = 0

    async def commit(self):
        self.commits += 1


def _user(email="user@yandex.ru"):
    return SimpleNamespace(
        id=1, email=email, password_hash=None, password_escrow=None, password_set_at=None
    )


@pytest.mark.parametrize("bad, code", [
    ("short", "password_too_short"),
    (" spaced-password", "password_spaces"),
    ("я" * 40, "password_too_long"),
])
def test_validate_rejects(bad, code):
    with pytest.raises(passwords.PasswordError) as error:
        passwords.validate_new_password(bad)
    assert error.value.code == code


async def test_set_password_stores_hash_and_escrow():
    user, db = _user(), _FakeDb()
    await passwords.set_password(db, user, "Leto-summer-2026")

    assert db.commits == 1
    assert isinstance(user.password_set_at, datetime)
    assert "Leto-summer-2026" not in user.password_escrow
    from app.utils.passwords import verify_password
    assert verify_password("Leto-summer-2026", user.password_hash)


async def test_set_password_without_email_uses_account_login():
    user = _user(email=None)
    await passwords.set_password(_FakeDb(), user, "Leto-summer-2026")
    assert user.password_set_at is not None
    assert passwords.login_for(user) == "leto1"


@pytest.mark.parametrize("login, expected", [
    ("leto561093", 561093),
    ("LETO-561093", 561093),
    (" 561093 ", 561093),
    ("user@yandex.ru", None),
    ("leto", None),
    ("letoabc", None),
])
def test_parse_login_id(login, expected):
    assert passwords.parse_login_id(login) == expected


async def test_check_guess_reports_similarity_without_password():
    user = _user()
    await passwords.set_password(_FakeDb(), user, "Leto-summer-2026")

    exact = passwords.check_guess(user, "Leto-summer-2026")
    assert exact["exact"] is True and exact["similarity"] == 100

    close = passwords.check_guess(user, "leto summer 2025")
    assert close["exact"] is False
    assert close["likelyOwner"] is True

    far = passwords.check_guess(user, "qwerty")
    assert far["likelyOwner"] is False
    assert "Leto-summer-2026" not in str(far)


def test_check_guess_without_password():
    assert passwords.check_guess(_user(), "anything") == {"passwordSet": False, "available": False}
