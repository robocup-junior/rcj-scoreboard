import logging

import pytest
from django.contrib.messages import constants as message_constants
from django.contrib.messages import get_messages
from django.contrib.messages.middleware import MessageMiddleware
from django.contrib.sessions.middleware import SessionMiddleware
from django.db import connection
from django.test import RequestFactory

from core.models import PendingToast
from core.tests.factories import UserFactory
from core.web.context_processors import pending_toasts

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
    with caplog.at_level(logging.ERROR, logger="core.web.context_processors"):
        [message] = drain(user)
    assert message.level == message_constants.INFO
    assert str(message) == "fallback"
    assert any("bogus" in record.getMessage() for record in caplog.records)
