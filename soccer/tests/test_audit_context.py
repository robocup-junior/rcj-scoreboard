"""``audit_context`` / ``actor_context`` layer on the request's auditlog context."""

import pytest
from auditlog.context import auditlog_value, set_extra_data
from auditlog.models import LogEntry
from django.db.models.signals import pre_save

from core.tests.factories import UserFactory, VenueFactory
from soccer.fixtures.common import actor_context, audit_context
from soccer.services.match_writes import log_result_change, snapshot
from soccer.tests.factories import MatchFactory

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _no_outer_audit_context():
    # auditlog's context managers never reset the ContextVar, so each test starts and ends unset.
    token = auditlog_value.set(None)
    yield
    auditlog_value.reset(token)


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
    entry = _latest_entry()
    assert (entry.actor_id, entry.remote_addr) == (user.pk, None)
    VenueFactory()
    assert _latest_entry().actor_id is None


def test_nested_additional_data_merges_with_the_outer_one():
    with (
        audit_context(additional_data={"via": "referee_app"}),
        audit_context(additional_data={"event": "x"}),
    ):
        VenueFactory()
    assert _latest_entry().additional_data == {"via": "referee_app", "event": "x"}


def test_explicit_result_marker_survives_an_active_context():
    match = MatchFactory()
    before = snapshot(match)
    match.home_goals = (match.home_goals or 0) + 1
    with audit_context(additional_data={"via": "referee_app"}):
        log_result_change(match, before, None, additional_data={"event": "match_reopen"})
    assert _latest_entry().additional_data == {"via": "referee_app", "event": "match_reopen"}
