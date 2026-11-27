"""The runtime audit guard (``tests/audit_guard.py``) flags exactly the unlogged bulk writes."""

import pytest
from auditlog.models import LogEntry
from django.db import transaction
from django.utils import timezone

from core.activity.audit import created_changes, log_bulk, seed_context, updated_changes
from core.models import League, Tournament
from core.tests.factories import LeagueFactory, TournamentFactory
from soccer.models import Match, MatchReferee
from soccer.tests.factories import MatchFactory, RefereeFactory
from tests import audit_guard

pytestmark = pytest.mark.django_db


@pytest.fixture
def flagged():
    """Reads (and then clears) what the running test's guard would fail it for."""
    guard = audit_guard._GUARD.get()

    def read():
        problems = audit_guard.unlogged(guard)
        guard.writes.clear()
        return problems

    guard.writes.clear()
    return read


def _referee_row(match):
    referee = RefereeFactory(tournament=match.stage.league.tournament)
    return MatchReferee(match=match, referee=referee, role=MatchReferee.Role.MAIN)


def test_unlogged_update_is_flagged(flagged):
    league = LeagueFactory()
    League.objects.filter(pk=league.pk).update(name="Renamed")
    (problem,) = flagged()
    assert problem.startswith("update of League at core/tests/test_audit_guard.py:")
    assert f"pk {league.pk}: no entry" in problem


def test_logged_update_passes(flagged):
    league = LeagueFactory()
    League.objects.filter(pk=league.pk).update(name="Renamed")
    log_bulk(
        [league],
        action=LogEntry.Action.UPDATE,
        changes_for=lambda o: updated_changes(o, name="Renamed"),
    )
    assert flagged() == []


def test_entry_must_name_every_changed_field(flagged):
    league = LeagueFactory()
    League.objects.filter(pk=league.pk).update(name="Renamed", abbrev="RN")
    log_bulk(
        [league],
        action=LogEntry.Action.UPDATE,
        changes_for=lambda o: updated_changes(o, name="Renamed"),
    )
    (problem,) = flagged()
    assert "entry lacks ['abbrev']" in problem


def test_zero_rows_and_unaudited_fields_need_no_entry(flagged):
    match = MatchFactory()
    Match.objects.filter(pk=-1).update(comment="nobody")
    League.objects.filter(pk=match.stage.league_id).update(name=match.stage.league.name)
    # ``version`` is excluded from Match's registration: a lock bump alone is not a change.
    Match.objects.filter(pk=match.pk).update(version=match.version + 1)
    # Nor is an auto-updated timestamp: the entry's own time says when.
    Match.objects.filter(pk=match.pk).update(updated_at=timezone.now())
    assert flagged() == []


def test_rolled_back_write_needs_no_entry(flagged):
    league = LeagueFactory()
    with pytest.raises(RuntimeError), transaction.atomic():
        League.objects.filter(pk=league.pk).update(name="Renamed")
        raise RuntimeError
    assert flagged() == []


def test_unlogged_bulk_create_is_flagged_also_with_ignore_conflicts(flagged):
    match = MatchFactory()
    MatchReferee.objects.bulk_create([_referee_row(match)])
    MatchReferee.objects.bulk_create([_referee_row(match)], ignore_conflicts=True)
    problems = flagged()
    assert len(problems) == 2
    assert all(p.startswith("create of MatchReferee") and "no CREATE entry" in p for p in problems)


def test_logged_bulk_create_passes(flagged):
    rows = MatchReferee.objects.bulk_create([_referee_row(MatchFactory())])
    log_bulk(rows, action=LogEntry.Action.CREATE, changes_for=created_changes)
    assert flagged() == []


def test_unlogged_bulk_update_is_flagged(flagged):
    leagues = [LeagueFactory(), LeagueFactory()]
    for league in leagues:
        league.name = f"{league.name}!"
    League.objects.bulk_update(leagues, ["name"])
    (problem,) = flagged()  # one problem for the call, not one per inner update()
    assert problem.startswith("update of League") and problem.count("no entry") == 2


def test_set_null_on_delete_is_tracked(flagged, monkeypatch):
    from core.activity import audit
    from core.models import Field
    from core.tests.factories import FieldFactory

    monkeypatch.setitem(audit._SET_NULL, Field, [])  # without core.activity.audit's own logging
    match = MatchFactory()
    match.field = FieldFactory(tournament=match.stage.league.tournament)
    match.save()
    match.field.delete()
    (problem,) = flagged()
    assert problem.startswith("update of Match") and f"pk {match.pk}" in problem


def test_unlogged_writes_block_is_not_checked(flagged):
    league = LeagueFactory()
    with audit_guard.unlogged_writes("checking the opt-out itself"):
        League.objects.filter(pk=league.pk).update(name="Renamed")
    assert flagged() == []
    with pytest.raises(TypeError), audit_guard.unlogged_writes(" "):
        pass


@pytest.mark.audit_unlogged("checking the opt-out marker itself")
def test_marked_test_is_not_checked():
    league = LeagueFactory()
    League.objects.filter(pk=league.pk).update(name="Renamed")
    assert audit_guard._GUARD.get() is None


@pytest.fixture
def unbumped():
    """Reads (and then clears) the token-bump problems the running test would fail for."""
    guard = audit_guard._GUARD.get()

    def read():
        problems = list(guard.unbumped)
        guard.unbumped.clear()
        return problems

    guard.unbumped.clear()
    return read


def _log_rename(tournament, name):
    log_bulk(
        [tournament],
        action=LogEntry.Action.UPDATE,
        changes_for=lambda o: updated_changes(o, name=name),
    )


def test_bulk_write_without_updated_at_is_flagged(unbumped):
    # Tournament has updated_at and no version: updated_at is its conflict token.
    tournament = TournamentFactory()
    Tournament.objects.filter(pk=tournament.pk).update(name="Renamed")
    _log_rename(tournament, "Renamed")
    (problem,) = unbumped()
    assert "update of Tournament at core/tests/test_audit_guard.py:" in problem
    assert "did not bump updated_at" in problem
    assert f"pk {tournament.pk}" in problem


def test_bulk_update_without_updated_at_is_flagged(unbumped):
    tournament = TournamentFactory()
    copy = Tournament.objects.get(pk=tournament.pk)
    copy.name = "Renamed"
    Tournament.objects.bulk_update([copy], ["name"])
    _log_rename(tournament, "Renamed")
    (problem,) = unbumped()
    assert "did not bump updated_at" in problem


def test_bulk_write_bumping_updated_at_passes(unbumped):
    tournament = TournamentFactory()
    Tournament.objects.filter(pk=tournament.pk).update(name="Renamed", updated_at=timezone.now())
    _log_rename(tournament, "Renamed")
    copy = Tournament.objects.get(pk=tournament.pk)
    copy.name = "Again"
    copy.updated_at = timezone.now()
    Tournament.objects.bulk_update([copy], ["name", "updated_at"])
    _log_rename(tournament, "Again")
    assert unbumped() == []


def test_seed_context_does_not_excuse_a_missing_bump(unbumped):
    tournament = TournamentFactory()
    with seed_context("test"):
        Tournament.objects.filter(pk=tournament.pk).update(name="Seeded")
        _log_rename(tournament, "Seeded")
    (problem,) = unbumped()
    assert "did not bump updated_at" in problem
    with seed_context("test"):
        Tournament.objects.filter(pk=tournament.pk).update(
            name="Seeded again", updated_at=timezone.now()
        )
        _log_rename(tournament, "Seeded again")
    assert unbumped() == []


def test_models_with_version_or_no_change_need_no_bump(unbumped):
    match = MatchFactory()
    # Match's token is ``version``: bumping it is the stamp.
    Match.objects.filter(pk=match.pk).update(version=match.version + 1)
    tournament = TournamentFactory()
    # A write that changes nothing leaves the token alone.
    Tournament.objects.filter(pk=tournament.pk).update(name=tournament.name)
    Tournament.objects.filter(pk=-1).update(name="nobody")
    assert unbumped() == []
