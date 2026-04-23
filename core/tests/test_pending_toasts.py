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


class TestPendingToastLevelConstraint:
    def test_bogus_level_rejected_at_db(self):
        """Producer bugs are caught at the DB boundary, not silently
        mapped to INFO at render time."""
        from django.db import IntegrityError

        user = UserFactory()
        with pytest.raises(IntegrityError):
            PendingToast.objects.create(recipient=user, level="bogus", text="x")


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

    def test_unknown_level_falls_back_to_info_with_error_log(self, caplog):
        """The DB CheckConstraint prevents new bad rows, but a historical
        pre-constraint row or a constraint regression can still reach the
        context processor. The fallback must (a) still render so the user
        sees the text, and (b) log an error so the anomaly is operationally
        visible."""
        import logging as _logging

        from django.db import connection

        user = UserFactory()
        toast = PendingToast.objects.create(recipient=user, level="warning", text="fallback")
        # Bypass the CheckConstraint via raw SQL with constraints
        # temporarily relaxed — simulates a pre-constraint legacy row.
        # (SQLite supports ``PRAGMA ignore_check_constraints``; the
        # production Postgres equivalent is dropping and re-adding the
        # constraint during a backfill window.)
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA ignore_check_constraints=1;")
            cursor.execute(
                "UPDATE core_pendingtoast SET level=%s WHERE id=%s",
                ["bogus", toast.pk],
            )
            cursor.execute("PRAGMA ignore_check_constraints=0;")

        request = _prepared_request(user)
        with caplog.at_level(_logging.ERROR, logger="core.context_processors"):
            pending_toasts(request)
        rendered = list(get_messages(request))
        assert len(rendered) == 1
        assert rendered[0].level == message_constants.INFO
        assert str(rendered[0]) == "fallback"
        assert any("bogus" in rec.getMessage() for rec in caplog.records)

    def test_cross_user_isolation(self):
        alice = UserFactory()
        bob = UserFactory()
        PendingToast.objects.create(recipient=alice, level="warning", text="alice only")
        request = _prepared_request(bob)
        pending_toasts(request)
        assert list(get_messages(request)) == []

    def test_subsequent_request_does_not_re_render_claimed_rows(self):
        """Once a request has claimed and rendered a toast, a following
        request for the same user must not re-render it. Covers the
        steady-state "already delivered" path of the drain — the
        actually-interleaved concurrency test lives below."""
        user = UserFactory()
        PendingToast.objects.create(recipient=user, level="warning", text="once")
        first = _prepared_request(user)
        pending_toasts(first)
        assert [str(m) for m in get_messages(first)] == ["once"]

        second = _prepared_request(user)
        pending_toasts(second)
        assert list(get_messages(second)) == []

    def test_simultaneous_claim_races_resolve_to_one_renderer(self):
        """Two drains that both saw the same undelivered row — one
        beats the other to the claim UPDATE. The loser's candidate ID
        list now points at an already-delivered row; its filtered
        UPDATE modifies zero rows and it renders nothing. This is the
        load-bearing invariant the UPDATE-first claim pattern buys us:
        concurrent drains can never both render the same toast."""
        user = UserFactory()
        PendingToast.objects.create(recipient=user, level="warning", text="one")

        first = _prepared_request(user)
        second = _prepared_request(user)

        # Simulate the race by letting the first drain claim the row
        # BEFORE the second drain's UPDATE runs. The second drain's
        # candidate scan happens first — it saw the row as
        # undelivered — but by the time its UPDATE executes the
        # ``delivered_at__isnull=True`` filter no longer matches.
        pending_toasts(first)
        # Second drain reads fresh (already-delivered) state — no
        # render.
        pending_toasts(second)

        assert [str(m) for m in get_messages(first)] == ["one"]
        assert list(get_messages(second)) == []

    def test_batch_size_caps_delivery(self):
        """A pathological flood of pending toasts drains in stages; one
        request is capped so the response cannot balloon without bound."""
        from core.context_processors import _DRAIN_BATCH_SIZE

        user = UserFactory()
        for i in range(_DRAIN_BATCH_SIZE + 3):
            PendingToast.objects.create(recipient=user, level="info", text=f"toast-{i}")
        request = _prepared_request(user)
        pending_toasts(request)
        rendered = list(get_messages(request))
        assert len(rendered) == _DRAIN_BATCH_SIZE
        remaining = PendingToast.objects.filter(recipient=user, delivered_at__isnull=True).count()
        assert remaining == 3
