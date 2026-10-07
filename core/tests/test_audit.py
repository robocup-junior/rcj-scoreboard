"""``core.audit``: context layering on the request's auditlog context, and bulk-write entries."""

from contextlib import nullcontext

import pytest
from auditlog.context import auditlog_value, disable_auditlog, set_extra_data
from auditlog.models import LogEntry
from django.db.models.signals import pre_save

from core.audit import (
    actor_context,
    audit_context,
    audited_update,
    log_created,
    log_row_changes,
)
from core.models import Venue
from core.tests.factories import TournamentFactory, UserFactory, VenueFactory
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


def test_a_finished_context_is_not_inherited():
    # auditlog leaves an exited block's value in its ContextVar (e.g. a finished request).
    with set_extra_data({"remote_addr": "10.0.0.1", "actor": UserFactory()}):
        pass
    with actor_context(None, event="x"):
        VenueFactory()
    entry = _latest_entry()
    assert (entry.actor_id, entry.remote_addr, entry.additional_data) == (
        None,
        None,
        {"event": "x"},
    )


def test_actor_context_without_actor_keeps_the_live_actor_and_tags():
    user = UserFactory()
    with set_extra_data({"actor": user}), actor_context(None, event="x", mode="y"):
        VenueFactory()
    entry = _latest_entry()
    assert (entry.actor_id, entry.additional_data) == (user.pk, {"event": "x", "mode": "y"})


def test_actor_context_with_neither_part_is_a_no_op():
    assert isinstance(actor_context(None), nullcontext)


def test_none_additional_data_keeps_the_outer_one():
    with audit_context(additional_data={"via": "x"}), audit_context(additional_data=None):
        VenueFactory()
    assert _latest_entry().additional_data == {"via": "x"}


def _bulk_venues(*names):
    tournament = TournamentFactory()
    return Venue.objects.bulk_create(Venue(tournament=tournament, name=n) for n in names)


def test_log_created_writes_the_create_entry_the_signal_would():
    user = UserFactory()
    venues = _bulk_venues("A", "B")
    with actor_context(user, event="x"):
        log_created(venues)
    for venue in venues:
        entry = LogEntry.objects.get_for_object(venue).get()
        assert entry.action == LogEntry.Action.CREATE
        assert entry.changes_dict["name"] == ["None", venue.name]
        assert (entry.actor_id, entry.additional_data) == (user.pk, {"event": "x"})


def test_log_created_refuses_rows_without_a_pk():
    with pytest.raises(ValueError, match="pk is unset"):
        log_created([Venue(name="A")])


def test_log_row_changes_logs_changed_rows_even_when_they_leave_the_filter():
    moved, kept = _bulk_venues("A", "B")
    with log_row_changes(Venue.objects.filter(pk__in=[moved.pk, kept.pk])):
        Venue.objects.filter(name="A").update(name="C")
    entry = LogEntry.objects.get_for_object(moved).get()
    assert (entry.action, entry.changes_dict) == (LogEntry.Action.UPDATE, {"name": ["A", "C"]})
    assert not LogEntry.objects.get_for_object(kept).exists()


def test_audited_update_returns_the_row_count_and_logs_each_row():
    venues = _bulk_venues("A", "B")
    qs = Venue.objects.filter(pk__in=[v.pk for v in venues])
    assert audited_update(qs, short_name="Z") == 2
    for venue in venues:
        entry = LogEntry.objects.get_for_object(venue).get()
        assert entry.changes_dict == {"short_name": ["", "Z"]}


def test_helpers_respect_disabled_auditlog():
    venues = _bulk_venues("A")
    with disable_auditlog():
        log_created(venues)
        audited_update(Venue.objects.filter(pk=venues[0].pk), name="Z")
    assert not LogEntry.objects.get_for_object(venues[0]).exists()
