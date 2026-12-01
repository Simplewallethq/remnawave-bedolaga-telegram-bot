from datetime import datetime, timedelta

from app.database.models import Subscription, SubscriptionStatus
from app.webapi.routes.subscriptions import _reported_used_trial_failed


def _sub(*, status, is_trial, used_trial_failed, days_left):
    return Subscription(
        status=status,
        is_trial=is_trial,
        used_trial_failed=used_trial_failed,
        end_date=datetime.utcnow() + timedelta(days=days_left),
    )


def test_paid_placeholder_is_not_reported_as_trial_denied():
    sub = _sub(status=SubscriptionStatus.ACTIVE.value, is_trial=False, used_trial_failed=True, days_left=28)
    assert _reported_used_trial_failed(sub) is False


def test_unpaid_placeholder_still_reported():
    sub = _sub(status=SubscriptionStatus.DISABLED.value, is_trial=False, used_trial_failed=True, days_left=0)
    assert _reported_used_trial_failed(sub) is True


def test_expired_paid_placeholder_reported():
    sub = _sub(status=SubscriptionStatus.ACTIVE.value, is_trial=False, used_trial_failed=True, days_left=-1)
    assert _reported_used_trial_failed(sub) is True


def test_flag_off_never_reported():
    sub = _sub(status=SubscriptionStatus.ACTIVE.value, is_trial=False, used_trial_failed=False, days_left=28)
    assert _reported_used_trial_failed(sub) is False
