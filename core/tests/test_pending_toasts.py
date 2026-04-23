"""Tests for the PendingToast model and context processor (#29)."""

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import constants as message_constants
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.test import RequestFactory
from django.utils import timezone

from core.context_processors import pending_toasts
from core.models import PendingToast
from core.tests.factories import UserFactory

pytestmark = pytest.mark.django_db


class TestPendingToastModel:
    def test_create_defaults(self):
        user = UserFactory()
        toast = PendingToast.objects.create(recipient=user, level="warning", text="hello")
        assert toast.delivered_at is None
        assert toast.created_at is not None
        assert toast.recipient == user
        assert toast.level == "warning"
        assert toast.text == "hello"

    def test_cascade_on_recipient_delete(self):
        user = UserFactory()
        PendingToast.objects.create(recipient=user, level="info", text="bye")
        user.delete()
        assert PendingToast.objects.count() == 0

    def test_str_contains_recipient_and_level(self):
        user = UserFactory()
        toast = PendingToast.objects.create(recipient=user, level="warning", text="hello")
        s = str(toast)
        assert user.email in s
        assert "warning" in s


def _prepared_request(user):
    """Build a GET request with session + messages middleware primed.

    The messages framework needs ``request.session`` and
    ``request._messages`` populated; both run via middleware in normal
    request handling, so replicate that here.
    """
    request = RequestFactory().get("/")
    SessionMiddleware(lambda r: None).process_request(request)
    request.session.save()
    MessageMiddleware(lambda r: None).process_request(request)
    request.user = user
    return request


class TestPendingToastContextProcessor:
    def test_anonymous_request_returns_empty(self):
        request = RequestFactory().get("/")
        request.user = AnonymousUser()
        assert pending_toasts(request) == {}

    def test_request_with_no_rows_is_noop(self):
        user = UserFactory()
        request = _prepared_request(user)
        pending_toasts(request)
        assert list(get_messages(request)) == []

    def test_undelivered_rows_render_and_mark_delivered(self):
        user = UserFactory()
        t1 = PendingToast.objects.create(recipient=user, level="warning", text="first")
        t2 = PendingToast.objects.create(recipient=user, level="info", text="second")
        request = _prepared_request(user)
        pending_toasts(request)
        rendered = [str(m) for m in get_messages(request)]
        assert rendered == ["first", "second"]
        t1.refresh_from_db()
        t2.refresh_from_db()
        assert t1.delivered_at is not None
        assert t2.delivered_at is not None

    def test_delivered_rows_do_not_re_render(self):
        user = UserFactory()
        PendingToast.objects.create(
            recipient=user,
            level="info",
            text="old",
            delivered_at=timezone.now(),
        )
        request = _prepared_request(user)
        pending_toasts(request)
        assert list(get_messages(request)) == []

    def test_unknown_level_falls_back_to_info(self):
        user = UserFactory()
        PendingToast.objects.create(recipient=user, level="bogus", text="fallback")
        request = _prepared_request(user)
        pending_toasts(request)
        rendered = list(get_messages(request))
        assert len(rendered) == 1
        assert rendered[0].level == message_constants.INFO
        assert str(rendered[0]) == "fallback"

    def test_cross_user_isolation(self):
        alice = UserFactory()
        bob = UserFactory()
        PendingToast.objects.create(recipient=alice, level="warning", text="alice only")
        request = _prepared_request(bob)
        pending_toasts(request)
        assert list(get_messages(request)) == []
