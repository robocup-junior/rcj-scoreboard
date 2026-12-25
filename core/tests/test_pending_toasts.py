import pytest
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import IntegrityError
from django.test import RequestFactory
from django.utils import timezone

from core.models import PendingToast
from core.tests.factories import UserFactory
from core.web.toasts import _claim_pending_toasts, pending_toasts

pytestmark = pytest.mark.django_db


def toast(user, text, level="info", **kwargs):
    return PendingToast.objects.create(recipient=user, level=level, text=text, **kwargs)


def drain(user):
    """Run the context processor on a fresh request; return the rendered messages."""
    request = RequestFactory().get("/")
    SessionMiddleware(lambda r: None).process_request(request)
    request.session.save()
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    assert pending_toasts(request) == {}
    return list(get_messages(request))


@pytest.mark.sweep
def test_bogus_level_rejected_by_db():
    with pytest.raises(IntegrityError):
        toast(UserFactory(), "x", level="bogus")


@pytest.mark.sweep
def test_drain_renders_undelivered_once_in_order():
    user = UserFactory()
    toast(user, "old", delivered_at=timezone.now())
    first = toast(user, "first", level="warning")
    second = toast(user, "second")
    toast(UserFactory(), "someone else's")
    assert [str(m) for m in drain(user)] == ["first", "second"]
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.delivered_at is not None and second.delivered_at is not None
    assert drain(user) == []


@pytest.mark.sweep
def test_concurrent_claims_never_double_deliver():
    user = UserFactory()
    one = toast(user, "one", level="warning")
    two = toast(user, "two")
    # Same candidate set: exactly one winner.
    now = timezone.now()
    assert [r.text for r in _claim_pending_toasts([one.pk], now=now)] == ["one"]
    assert _claim_pending_toasts([one.pk], now=now) == []
    # Overlapping set with the same timestamp only wins the unclaimed row.
    assert [r.text for r in _claim_pending_toasts([one.pk, two.pk], now=now)] == ["two"]
