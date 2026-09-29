import logging

import pytest
from django.contrib.auth.models import AnonymousUser
from django.contrib.messages import constants as message_constants
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import IntegrityError, connection
from django.test import RequestFactory
from django.utils import timezone

from core.context_processors import _DRAIN_BATCH_SIZE, _claim_pending_toasts, pending_toasts
from core.models import PendingToast
from core.tests.factories import UserFactory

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


def test_bogus_level_rejected_by_db():
    with pytest.raises(IntegrityError):
        toast(UserFactory(), "x", level="bogus")


def test_anonymous_request_is_noop():
    request = RequestFactory().get("/")
    request.user = AnonymousUser()
    assert pending_toasts(request) == {}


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


def _force_bogus_level(row):
    """Simulate a legacy row written before the level CheckConstraint existed."""
    if connection.vendor == "sqlite":
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA ignore_check_constraints=1;")
            cursor.execute("UPDATE core_pendingtoast SET level=%s WHERE id=%s", ["bogus", row.pk])
            cursor.execute("PRAGMA ignore_check_constraints=0;")
        return
    # Postgres has no toggle, so drop the constraint; the DDL is rolled back
    # with the test transaction. Deferred FK triggers queued by the INSERT
    # would block ALTER TABLE, so fire them first.
    constraint = next(
        c for c in PendingToast._meta.constraints if c.name == "core_pendingtoast_level_in_choices"
    )
    with connection.cursor() as cursor:
        cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
    with connection.schema_editor() as editor:
        editor.remove_constraint(PendingToast, constraint)
    PendingToast.objects.filter(pk=row.pk).update(level="bogus")


def test_unknown_level_renders_as_info_and_logs(caplog):
    user = UserFactory()
    row = toast(user, "fallback", level="warning")
    _force_bogus_level(row)
    with caplog.at_level(logging.ERROR, logger="core.context_processors"):
        [message] = drain(user)
    assert message.level == message_constants.INFO
    assert str(message) == "fallback"
    assert any("bogus" in record.getMessage() for record in caplog.records)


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


def test_batch_size_caps_one_drain():
    user = UserFactory()
    for i in range(_DRAIN_BATCH_SIZE + 3):
        toast(user, f"toast-{i}")
    assert len(drain(user)) == _DRAIN_BATCH_SIZE
    assert PendingToast.objects.filter(recipient=user, delivered_at__isnull=True).count() == 3
