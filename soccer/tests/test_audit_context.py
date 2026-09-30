"""``audit_context`` / ``actor_context`` layer on the request's auditlog context."""

import pytest
from auditlog.context import set_extra_data
from auditlog.models import LogEntry
from django.db.models.signals import pre_save

from core.tests.factories import UserFactory, VenueFactory
from soccer.fixtures.common import actor_context, audit_context

pytestmark = pytest.mark.django_db


def _latest_entry():
    return LogEntry.objects.latest("id")


def test_nested_context_inherits_and_then_restores_the_request_context():
    user = UserFactory()
    receivers_before = len(pre_save._live_receivers(LogEntry)[0])
    # Stands in for AuditlogMiddleware, which wraps every request the same way.
    with set_extra_data({"remote_addr": "10.0.0.1", "actor": None}):
        with audit_context(actor=user, additional_data={"via": "referee_app"}):
            with actor_context(user):
                VenueFactory()
            nested = _latest_entry()
        VenueFactory()
        after = _latest_entry()
    assert (nested.actor_id, nested.remote_addr, nested.additional_data) == (
        user.pk,
        "10.0.0.1",
        {"via": "referee_app"},
    )
    assert (after.actor_id, after.remote_addr, after.additional_data) == (None, "10.0.0.1", None)
    assert len(pre_save._live_receivers(LogEntry)[0]) == receivers_before


def test_actor_context_without_an_outer_context():
    user = UserFactory()
    with actor_context(user):
        VenueFactory()
    assert _latest_entry().actor_id == user.pk
    VenueFactory()
    assert _latest_entry().actor_id is None
