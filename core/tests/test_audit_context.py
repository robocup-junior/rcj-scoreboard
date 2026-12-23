"""``audit_context`` / ``actor_context`` layer on auditlog's context and keep the stamp."""

import pytest
from auditlog.context import auditlog_value, set_extra_data
from auditlog.models import LogEntry
from django.db import transaction
from django.db.models.signals import pre_save

from core.activity.audit import AuditScopeError, audit_context, log_change
from core.tests.factories import TeamFactory, UserFactory
from soccer.fixtures.common import actor_context
from soccer.services.match_writes import log_result_change, snapshot
from soccer.tests.factories import MatchFactory
from tests.helpers import entry_markers

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


@pytest.fixture(autouse=True)
def _no_outer_audit_context():
    # auditlog's context managers never reset the ContextVar, so each test starts and ends unset.
    token = auditlog_value.set(None)
    yield
    auditlog_value.reset(token)


def _latest_entry():
    return LogEntry.objects.latest("id")


def _receivers():
    return len(pre_save._live_receivers(LogEntry)[0])


def _signal_entry_gets_the_markers_and_its_tournament():
    auditlog_value.set(None)  # the cases run one after another in a test
    with audit_context(additional_data={"operation": "x"}):
        team = TeamFactory()
    assert entry_markers(_latest_entry()) == {
        "operation": "x",
        "tournament_id": team.league.tournament_id,
    }


def _log_change_entry_gets_the_markers_and_its_tournament():
    auditlog_value.set(None)  # the cases run one after another in a test
    match = MatchFactory()
    with audit_context(additional_data={"operation": "x", "via": "outer"}):
        entry = log_change(match, action=LogEntry.Action.UPDATE, changes={}, extra={"via": "own"})
    # An explicit marker wins over the context's; the tournament always comes from the object.
    assert entry_markers(entry) == {
        "operation": "x",
        "via": "own",
        "tournament_id": match.stage.league.tournament_id,
    }


def _a_context_cannot_supply_the_tournament():
    auditlog_value.set(None)  # the cases run one after another in a test
    with pytest.raises(AuditScopeError), audit_context(additional_data={"tournament_id": 1}):
        pass


def _auditlogs_own_additional_data_context_is_refused():
    auditlog_value.set(None)  # the cases run one after another in a test
    # Its receiver runs after the stamp and would overwrite the whole additional_data.
    before = LogEntry.objects.count()
    with (
        pytest.raises(AuditScopeError),
        transaction.atomic(),
        set_extra_data({"additional_data": {"event": "x"}}),
    ):
        TeamFactory()
    assert LogEntry.objects.count() == before


def _nested_context_inherits_and_then_restores_the_request_context():
    auditlog_value.set(None)  # the cases run one after another in a test
    user = UserFactory()
    receivers_before = _receivers()
    # Stands in for AuditlogMiddleware, which wraps every request the same way.
    with set_extra_data({"remote_addr": "10.0.0.1", "actor": None}):
        with audit_context(actor=user, additional_data={"via": "app"}):
            with actor_context(user):
                team = TeamFactory()
            nested = _latest_entry()
        TeamFactory(league=team.league)
        after = _latest_entry()
    tournament_id = team.league.tournament_id
    assert (nested.actor_id, nested.remote_addr, entry_markers(nested)) == (
        user.pk,
        "10.0.0.1",
        {"via": "app", "tournament_id": tournament_id},
    )
    assert (after.actor_id, after.remote_addr, entry_markers(after)) == (
        None,
        "10.0.0.1",
        {"tournament_id": tournament_id},
    )
    assert _receivers() == receivers_before


def _actor_context_without_an_outer_context():
    auditlog_value.set(None)  # the cases run one after another in a test
    user = UserFactory()
    with actor_context(user):
        TeamFactory()
    entry = _latest_entry()
    assert (entry.actor_id, entry.remote_addr) == (user.pk, None)
    TeamFactory()
    assert _latest_entry().actor_id is None


def _an_exited_context_is_not_inherited():
    auditlog_value.set(None)  # the cases run one after another in a test
    # A finished request leaves its value in auditlog's ContextVar.
    with set_extra_data({"remote_addr": "10.0.0.1", "actor": UserFactory()}):
        pass
    user = UserFactory()
    with actor_context(user):
        TeamFactory()
    assert (_latest_entry().actor_id, _latest_entry().remote_addr) == (user.pk, None)


def _nested_additional_data_merges_with_the_outer_one_and_is_restored():
    auditlog_value.set(None)  # the cases run one after another in a test
    with audit_context(additional_data={"via": "app"}):
        with audit_context(additional_data={"operation": "x"}):
            team = TeamFactory()
        nested = _latest_entry()
        with audit_context(additional_data=None):
            TeamFactory(league=team.league)
        kept = _latest_entry()
    TeamFactory(league=team.league)
    tournament_id = team.league.tournament_id
    assert entry_markers(nested) == {"via": "app", "operation": "x", "tournament_id": tournament_id}
    assert entry_markers(kept) == {"via": "app", "tournament_id": tournament_id}
    assert entry_markers(_latest_entry()) == {"tournament_id": tournament_id}


def _explicit_result_marker_survives_an_active_context():
    auditlog_value.set(None)  # the cases run one after another in a test
    match = MatchFactory()
    before = snapshot(match)
    match.home_goals = (match.home_goals or 0) + 1
    with audit_context(additional_data={"via": "app"}):
        log_result_change(match, before, None, additional_data={"event": "match_reopen"})
    assert entry_markers(_latest_entry()) == {
        "via": "app",
        "event": "match_reopen",
        "tournament_id": match.stage.league.tournament_id,
    }


def _result_entries_read_like_signal_written_ones():
    auditlog_value.set(None)  # the cases run one after another in a test
    match = MatchFactory(home_goals=None, away_goals=None)
    reporter = UserFactory()
    before = snapshot(match)
    match.home_goals = 2
    match.reported_by = reporter
    log_result_change(match, before, None)
    changes = _latest_entry().changes_dict
    assert changes["home_goals"] == ["None", "2"]
    assert changes["reported_by"] == ["None", str(reporter.pk)]
    assert "reported_by_id" not in changes


def test_audit_context_stamps_the_markers_and_the_tournament():
    _signal_entry_gets_the_markers_and_its_tournament()
    _log_change_entry_gets_the_markers_and_its_tournament()
    _a_context_cannot_supply_the_tournament()
    _auditlogs_own_additional_data_context_is_refused()
    _nested_additional_data_merges_with_the_outer_one_and_is_restored()
    _explicit_result_marker_survives_an_active_context()
    _result_entries_read_like_signal_written_ones()


@pytest.mark.sweep
def test_actor_context_layers_on_the_request_context_and_restores_it():
    _nested_context_inherits_and_then_restores_the_request_context()
    _actor_context_without_an_outer_context()
    _an_exited_context_is_not_inherited()
