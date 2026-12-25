"""Propagating SE feeder results into dependent placeholder slots."""

import threading

import pytest
from auditlog.models import LogEntry
from django.db import connections, transaction
from django.utils import timezone

from core.archive import lock_tournament
from core.models import Stage
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.generate import generate_fixtures
from soccer.fixtures.resolve import resolve_downstream_placeholders, winner_loser
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match, MatchReferee
from soccer.referees.assignments import CONFLICT_UNASSIGN_EVENT, assign_referee
from soccer.services.match_reopen import reopen_match
from soccer.services.match_writes import propagate_result
from soccer.tests.factories import (
    MatchFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
    make_soccer_stage,
    report_match,
)
from tests.audit_guard import unlogged_writes
from tests.facets import facet, run_facets
from tests.helpers import make_caller

S = Match.Status
_CLEARED = {
    "home_goals": None,
    "away_goals": None,
    "home_points": None,
    "away_points": None,
    "reported_by": None,
    "reported_at": None,
}


def facet_winner_loser():
    """Shapes are written with ``update()`` since several are invalid for ``save()``."""
    match = MatchFactory()
    home, away = match.home_team, match.away_team
    for status, goals, points, expected in [
        (S.COMPLETED, (2, 2), (1, 1), None),  # draws slip in only via bulk paths
        (S.FORFEITED, (None, None), (0, 3), "away"),
        (S.FORFEITED, (None, None), (0, 0), None),
    ]:
        with unlogged_writes("test data: result shapes save() would refuse"):
            Match.objects.filter(pk=match.pk).update(
                status=status,
                home_goals=goals[0],
                away_goals=goals[1],
                home_points=points[0],
                away_points=points[1],
            )
        match.refresh_from_db()
        want = {"home": (home, away), "away": (away, home), None: (None, None)}[expected]
        assert winner_loser(match) == want, (status, points)


def _bracket(size=4, *, bronze=True, abbrev=None, stage_order=None):
    """Generated SE bracket keyed by label (``SF1``, ``F``, ``3RD``, ...)."""
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, **({"abbrev": abbrev} if abbrev else {}))
    stage, _ = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM,
        entries=size,
        se_bracket_size=size,
        third_place_match=bronze,
        league=league,
    )
    if stage_order is not None:
        with unlogged_writes("test data: the stage order"):
            Stage.objects.filter(pk=stage.pk).update(order=stage_order)
    return {m.code.rsplit(":", 1)[1]: m for m in generate_fixtures(stage)}


def _fresh(*matches):
    for m in matches:
        m.refresh_from_db()
    return matches


def facet_a_bracket_routes_winners_and_losers_follows_a_feeder_back_and_refuses_what_it_cannot():
    m = _bracket()
    sf1, sf2 = m["SF1"], m["SF2"]
    report_match(sf1, 3, 1)
    assert resolve_downstream_placeholders(sf1) == 2
    final, bronze = _fresh(m["F"], m["3RD"])
    assert (final.home_team_id, final.away_team) == (sf1.home_team_id, None)
    assert (bronze.home_team_id, bronze.away_team) == (sf1.away_team_id, None)
    assert final.version == bronze.version == 1
    assert resolve_downstream_placeholders(sf1) == 0  # once
    assert _fresh(m["F"])[0].version == 1

    # Forfeit points decide the routing (a withdrawal forfeit too).
    points_win = sf1.stage.league.tournament.points_win
    report_match(sf2, 0, 0, status=S.WITHDRAWN_FORFEIT, home_points=points_win, away_points=0)
    resolve_downstream_placeholders(sf2)
    final, bronze = _fresh(m["F"], m["3RD"])
    assert (final.home_team_id, final.away_team_id) == (sf1.home_team_id, sf2.home_team_id)
    assert (bronze.home_team_id, bronze.away_team_id) == (sf1.away_team_id, sf2.away_team_id)

    # A reopened or cancelled feeder clears its scheduled dependents.
    for rollback in ({"status": S.SCHEDULED, **_CLEARED}, {"status": S.CANCELLED, **_CLEARED}):
        with unlogged_writes("test data: a reopened or cancelled feeder"):
            Match.objects.filter(pk=sf1.pk).update(**rollback)
        assert resolve_downstream_placeholders(*_fresh(sf1)) == 2
        final, bronze = _fresh(m["F"], m["3RD"])
        assert final.home_team is None and bronze.home_team is None
        assert final.away_team_id == sf2.home_team_id  # the other feeder's slot stays
        with unlogged_writes("test data: the feeder is scheduled again"):
            Match.objects.filter(pk=sf1.pk).update(status=S.SCHEDULED)
        report_match(*_fresh(sf1), 3, 1)
        resolve_downstream_placeholders(sf1)

    # It refuses a bye feeder and a reported feeder without a winner.
    with unlogged_writes("test data: a bye feeder"):
        Match.objects.filter(pk=sf1.pk).update(is_bye=True)
    with pytest.raises(FixtureGenerationError, match="bye feeder"):
        resolve_downstream_placeholders(*_fresh(sf1))
    with unlogged_writes("test data: a reported feeder without a winner"):
        Match.objects.filter(pk=sf1.pk).update(
            is_bye=False,
            status=S.COMPLETED,
            home_goals=2,
            away_goals=2,
            home_points=1,
            away_points=1,
        )
    with pytest.raises(FixtureGenerationError, match="no winner could be determined"):
        resolve_downstream_placeholders(*_fresh(sf1))
    # ... and to change a dependent that is no longer scheduled.
    report_match(sf1, 3, 1, home_points=3, away_points=0)
    report_match(*_fresh(m["F"]), 1, 0)
    with unlogged_writes("test data: a feeder put back to scheduled"):
        Match.objects.filter(pk=sf1.pk).update(status=S.SCHEDULED, **_CLEARED)
    with pytest.raises(FixtureGenerationError, match="reopen it first"):
        resolve_downstream_placeholders(*_fresh(sf1))
    # A tied feeder without dependents is a no-op.
    match = MatchFactory()
    with unlogged_writes("test data: a completed drawn match set up directly"):
        Match.objects.filter(pk=match.pk).update(
            status=S.COMPLETED, home_goals=1, away_goals=1, home_points=1, away_points=1
        )
    assert resolve_downstream_placeholders(*_fresh(match)) == 0


def facet_a_corrected_semi_final_reaches_the_final_after_the_third_place_match_is_played():
    m = _bracket()
    actor = UserFactory()

    def enter(label, *goals):
        match = report_match(*_fresh(m[label]), *goals, home_points=None, away_points=None)
        return propagate_result(match, actor=actor).complete

    assert all(enter(label, 1, 0) for label in ("SF1", "SF2", "3RD"))
    sf1, sf2 = m["SF1"], m["SF2"]
    assert not enter("SF1", 0, 1)  # the third-place match is played: it keeps its teams
    final, bronze = _fresh(m["F"], m["3RD"])
    assert (final.home_team_id, final.away_team_id) == (sf1.away_team_id, sf2.home_team_id)
    assert (bronze.home_team_id, bronze.away_team_id) == (sf1.away_team_id, sf2.away_team_id)

    # Reopened, it takes the teams its semi-finals send now.
    assert reopen_match(match=bronze, actor=actor, submitted_version=bronze.version).ok
    assert (bronze.home_team_id, bronze.away_team_id) == (sf1.home_team_id, sf2.away_team_id)


def facet_quarter_finals_fill_semis_but_not_the_final_and_never_cross_tournaments():
    m = _bracket(8)
    for label, goals in (("QF1", (2, 0)), ("QF2", (1, 2)), ("QF3", (3, 0)), ("QF4", (0, 1))):
        report_match(m[label], *goals)
        resolve_downstream_placeholders(m[label])
    sf1, sf2, final = _fresh(m["SF1"], m["SF2"], m["F"])
    assert (sf1.home_team_id, sf1.away_team_id) == (m["QF1"].home_team_id, m["QF2"].away_team_id)
    assert (sf2.home_team_id, sf2.away_team_id) == (m["QF3"].home_team_id, m["QF4"].away_team_id)
    assert (final.home_team, final.away_team) == (None, None)

    # Another tournament with colliding codes is not touched.
    a = _bracket(abbrev="LW", stage_order=1)
    b = _bracket(abbrev="LW", stage_order=1)
    assert a["SF1"].code == b["SF1"].code
    report_match(a["SF1"], 3, 1)
    resolve_downstream_placeholders(a["SF1"])
    assert _fresh(a["F"])[0].home_team_id == a["SF1"].home_team_id
    assert _fresh(b["F"])[0].home_team is None


@pytest.mark.django_db(transaction=True)
def test_it_refuses_outside_a_transaction_and_concurrent_semis_both_land_in_the_final():
    m = _bracket()
    report_match(m["SF1"], 3, 1)
    with pytest.raises(RuntimeError, match=r"transaction\.atomic"):
        resolve_downstream_placeholders(m["SF1"])
    report_match(m["SF2"], 2, 0)
    errors = []

    def resolve(pk):
        try:
            with transaction.atomic():
                match = Match.objects.get(pk=pk)
                lock_tournament(match.tournament_id)
                resolve_downstream_placeholders(match)
        except Exception as exc:
            errors.append(exc)
        finally:
            # Threads open their own connection; psycopg warns if it leaks.
            connections.close_all()

    threads = [threading.Thread(target=resolve, args=(m[label].pk,)) for label in ("SF1", "SF2")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not errors, errors
    final = _fresh(m["F"])[0]
    assert (final.home_team_id, final.away_team_id) == (
        m["SF1"].home_team_id,
        m["SF2"].home_team_id,
    )


def facet_a_slot_that_fills_with_a_team_a_referee_conflicts_with_unassigns_that_referee(client):
    """A slot that fills with a team one of the match's referees conflicts with (#382)."""
    m = _bracket()
    final = m["F"]
    final.scheduled_start = timezone.now()
    final.save()
    tournament = final.stage.league.tournament

    def referee(name):
        return RefereeFactory(tournament=tournament, person__last_name=name)

    conflicted = referee("Conflicted")
    RefereeTeamConflictFactory(referee=conflicted, team=m["SF1"].home_team, reason="Private")
    assign_referee(final, conflicted)
    actor = UserFactory()
    client.force_login(make_caller("host", tournament))

    sf1 = report_match(m["SF1"], 3, 1)
    assert propagate_result(sf1, actor=actor).complete
    final.refresh_from_db()
    assert final.home_team_id == sf1.home_team_id
    assert not final.match_referees.exists()
    [entry] = LogEntry.objects.get_for_model(MatchReferee).filter(action=LogEntry.Action.DELETE)
    assert entry.actor == actor
    assert entry.additional_data["event"] == CONFLICT_UNASSIGN_EVENT
    assert entry.additional_data["conflict"] == (
        f"conflict of interest with the home team ({sf1.home_team.name})"
    )
    assert "Private" not in str(entry.additional_data)

    # A confirmed conflict with the team already there stays; a shared affiliation unassigns like
    # a recorded conflict, for an organization and for a region.
    confirmed, free = referee("Confirmed"), referee("Free")
    RefereeTeamConflictFactory(referee=confirmed, team=final.home_team)
    assign_referee(final, confirmed, confirm_conflict=True)
    assign_referee(final, free, MatchReferee.Role.ASSISTANT)
    shared = {"organization": referee("SharedOrg"), "region": referee("SharedRegion")}
    team = m["SF2"].home_team
    with unlogged_writes("test data"):
        team.organizations, team.regions = ["Alpha"], ["germany"]
        team.save()
        shared["organization"].organizations = ["ALPHA"]
        shared["organization"].save()
        shared["region"].regions = ["germany"]
        shared["region"].save()
    for who in shared.values():
        assign_referee(final, who, MatchReferee.Role.ASSISTANT)

    report_match(m["SF2"], 2, 0)
    resolve_downstream_placeholders(m["SF2"])

    assert set(final.match_referees.values_list("referee_id", flat=True)) == {confirmed.pk, free.pk}
    notes = [
        e.additional_data["conflict"]
        for e in LogEntry.objects.get_for_model(MatchReferee).filter(action=LogEntry.Action.DELETE)
        if e.pk != entry.pk
    ]
    assert any("same organization" in n for n in notes) and any("same region" in n for n in notes)


def _page_playoff(size=4):
    stage, _ = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM,
        entries=size,
        se_bracket_size=size,
        knockout_format="page_playoff",
        third_place_match=size == 4,
    )
    return {m.code.rpartition(":")[2]: m for m in generate_fixtures(stage)}


def facet_a_page_playoff_routes_its_winner_to_the_final_and_its_loser_to_third_place():
    m = _page_playoff()
    report_match(m["PO"], 1, 2)
    assert resolve_downstream_placeholders(m["PO"]) == 2
    final, third = _fresh(m["F"], m["3RD"])
    assert final.home_team_id == m["F"].home_team_id  # the top seed waited
    assert final.away_team_id == m["PO"].away_team_id
    assert third.away_team_id == m["PO"].home_team_id
    assert third.home_team_id is not None  # seed 4 was there from the start

    # Without a third place match only the final fills.
    m = _page_playoff(3)
    report_match(m["PO"], 3, 0)
    assert resolve_downstream_placeholders(m["PO"]) == 1
    assert _fresh(m["F"])[0].away_team_id == m["PO"].home_team_id


@pytest.mark.sweep
@pytest.mark.django_db
def test_resolving_feeders(client):
    """Feeder results into dependent slots: one bracket per facet, each rolled back (run_facets)."""
    run_facets(
        locals(),
        facet_winner_loser,
        facet_a_bracket_routes_winners_and_losers_follows_a_feeder_back_and_refuses_what_it_cannot,
        facet_quarter_finals_fill_semis_but_not_the_final_and_never_cross_tournaments,
        facet_a_slot_that_fills_with_a_team_a_referee_conflicts_with_unassigns_that_referee,
        facet_a_page_playoff_routes_its_winner_to_the_final_and_its_loser_to_third_place,
    )
    with facet("corrected semi-final"):  # reopening needs the outermost transaction
        facet_a_corrected_semi_final_reaches_the_final_after_the_third_place_match_is_played()
