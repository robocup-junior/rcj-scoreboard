"""Propagating SE feeder results into dependent placeholder slots."""

import threading

import pytest
from django.db import connection, connections, transaction

from core.models import Stage
from core.tests.factories import LeagueFactory, TournamentFactory
from soccer.fixtures import (
    FixtureGenerationError,
    generate_single_elim,
    resolve_downstream_placeholders,
)
from soccer.fixtures.resolve import _winner_loser
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import MatchFactory, make_soccer_stage, report_match

S = Match.Status
_CLEARED = {
    "home_goals": None,
    "away_goals": None,
    "home_points": None,
    "away_points": None,
    "reported_by": None,
    "reported_at": None,
}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("status", "goals", "points", "expected"),
    [
        (S.SCHEDULED, (None, None), (None, None), None),
        (S.CANCELLED, (None, None), (None, None), None),
        (S.COMPLETED, (3, 1), (3, 0), "home"),
        (S.COMPLETED, (1, 3), (0, 3), "away"),
        (S.COMPLETED, (2, 2), (1, 1), None),  # draws slip in only via bulk paths
        (S.COMPLETED, (None, None), (None, None), None),
        (S.FORFEITED, (None, None), (3, 0), "home"),
        (S.FORFEITED, (None, None), (0, 3), "away"),
        (S.FORFEITED, (None, None), (0, 0), None),
        (S.WITHDRAWN_FORFEIT, (0, 0), (3, 0), "home"),
    ],
)
def test_winner_loser(status, goals, points, expected):
    """Shapes are written with ``update()`` since several are invalid for ``save()``."""
    match = MatchFactory()
    Match.objects.filter(pk=match.pk).update(
        status=status,
        home_goals=goals[0],
        away_goals=goals[1],
        home_points=points[0],
        away_points=points[1],
    )
    match.refresh_from_db()
    home, away = match.home_team, match.away_team
    want = {"home": (home, away), "away": (away, home), None: (None, None)}[expected]
    assert _winner_loser(match) == want


def _bracket(size=4, *, bronze=True, abbrev=None, stage_order=None):
    """Generated SE bracket keyed by label (``SF1``, ``F``, ``3RD``, ...)."""
    tournament = TournamentFactory(has_third_place_match=bronze)
    league = LeagueFactory(tournament=tournament, **({"abbrev": abbrev} if abbrev else {}))
    stage, _ = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM, entries=size, se_bracket_size=size, league=league
    )
    if stage_order is not None:
        Stage.objects.filter(pk=stage.pk).update(order=stage_order)
    return {m.code.rsplit(":", 1)[1]: m for m in generate_single_elim(stage)}


def _fresh(*matches):
    for m in matches:
        m.refresh_from_db()
    return matches


@pytest.mark.django_db
class TestResolve:
    def test_winner_fills_final_and_loser_fills_bronze_once(self):
        m = _bracket()
        report_match(m["SF1"], 3, 1)
        assert resolve_downstream_placeholders(m["SF1"]) == 2
        final, bronze = _fresh(m["F"], m["3RD"])
        assert (final.home_team_id, final.away_team) == (m["SF1"].home_team_id, None)
        assert (bronze.home_team_id, bronze.away_team) == (m["SF1"].away_team_id, None)
        assert final.version == bronze.version == 1
        assert resolve_downstream_placeholders(m["SF1"]) == 0
        assert _fresh(m["F"])[0].version == 1

    def test_both_semis_route_winners_and_losers(self):
        m = _bracket()
        report_match(m["SF1"], 3, 1)
        report_match(m["SF2"], 0, 2)
        resolve_downstream_placeholders(m["SF1"])
        resolve_downstream_placeholders(m["SF2"])
        final, bronze = _fresh(m["F"], m["3RD"])
        assert (final.home_team_id, final.away_team_id) == (
            m["SF1"].home_team_id,
            m["SF2"].away_team_id,
        )
        assert (bronze.home_team_id, bronze.away_team_id) == (
            m["SF1"].away_team_id,
            m["SF2"].home_team_id,
        )

    def test_without_bronze_only_the_final_is_written(self):
        m = _bracket(bronze=False)
        assert "3RD" not in m
        report_match(m["SF1"], 3, 1)
        assert resolve_downstream_placeholders(m["SF1"]) == 1

    def test_quarter_finals_fill_semis_but_not_the_final(self):
        m = _bracket(8)
        for label, goals in (("QF1", (2, 0)), ("QF2", (1, 2)), ("QF3", (3, 0)), ("QF4", (0, 1))):
            report_match(m[label], *goals)
            resolve_downstream_placeholders(m[label])
        sf1, sf2, final = _fresh(m["SF1"], m["SF2"], m["F"])
        assert (sf1.home_team_id, sf1.away_team_id) == (
            m["QF1"].home_team_id,
            m["QF2"].away_team_id,
        )
        assert (sf2.home_team_id, sf2.away_team_id) == (
            m["QF3"].home_team_id,
            m["QF4"].away_team_id,
        )
        assert (final.home_team, final.away_team) == (None, None)

    @pytest.mark.parametrize(
        ("status", "goals"), [(S.FORFEITED, (None, None)), (S.WITHDRAWN_FORFEIT, (0, 0))]
    )
    def test_forfeit_points_decide_the_routing(self, status, goals):
        m = _bracket()
        sf1 = m["SF1"]
        points_win = sf1.stage.league.tournament.points_win
        report_match(sf1, *goals, status=status, home_points=points_win, away_points=0)
        resolve_downstream_placeholders(sf1)
        final, bronze = _fresh(m["F"], m["3RD"])
        assert (final.home_team_id, bronze.home_team_id) == (sf1.home_team_id, sf1.away_team_id)

    @pytest.mark.parametrize(
        "rollback", [{"status": S.SCHEDULED, **_CLEARED}, {"status": S.CANCELLED, **_CLEARED}]
    )
    def test_reopened_or_cancelled_feeder_clears_scheduled_dependents(self, rollback):
        m = _bracket()
        report_match(m["SF1"], 3, 1)
        resolve_downstream_placeholders(m["SF1"])
        Match.objects.filter(pk=m["SF1"].pk).update(**rollback)
        assert resolve_downstream_placeholders(*_fresh(m["SF1"])) == 2
        final, bronze = _fresh(m["F"], m["3RD"])
        assert final.home_team is None
        assert bronze.home_team is None

    def test_refuses_to_change_a_dependent_that_is_no_longer_scheduled(self):
        m = _bracket()
        report_match(m["SF1"], 3, 1)
        report_match(m["SF2"], 2, 0)
        resolve_downstream_placeholders(m["SF1"])
        resolve_downstream_placeholders(m["SF2"])
        report_match(*_fresh(m["F"]), 1, 0)
        Match.objects.filter(pk=m["SF1"].pk).update(status=S.SCHEDULED, **_CLEARED)
        with pytest.raises(FixtureGenerationError, match="reopen it first"):
            resolve_downstream_placeholders(*_fresh(m["SF1"]))

    def test_refuses_bye_feeder(self):
        sf1 = _bracket()["SF1"]
        Match.objects.filter(pk=sf1.pk).update(is_bye=True)
        with pytest.raises(FixtureGenerationError, match="bye feeder"):
            resolve_downstream_placeholders(*_fresh(sf1))

    def test_refuses_reported_feeder_without_a_winner(self):
        sf1 = _bracket()["SF1"]
        Match.objects.filter(pk=sf1.pk).update(
            status=S.COMPLETED, home_goals=2, away_goals=2, home_points=1, away_points=1
        )
        with pytest.raises(FixtureGenerationError, match="no winner could be determined"):
            resolve_downstream_placeholders(*_fresh(sf1))

    def test_does_not_cross_into_another_tournament_with_colliding_codes(self):
        a = _bracket(abbrev="LW", stage_order=1)
        b = _bracket(abbrev="LW", stage_order=1)
        assert a["SF1"].code == b["SF1"].code
        report_match(a["SF1"], 3, 1)
        resolve_downstream_placeholders(a["SF1"])
        assert _fresh(a["F"])[0].home_team_id == a["SF1"].home_team_id
        assert _fresh(b["F"])[0].home_team is None


@pytest.mark.django_db(transaction=True)
def test_refuses_to_run_outside_a_transaction():
    sf1 = _bracket()["SF1"]
    report_match(sf1, 3, 1)
    with pytest.raises(RuntimeError, match=r"transaction\.atomic"):
        resolve_downstream_placeholders(sf1)


@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores select_for_update.")
def test_concurrent_semis_both_land_in_the_final():
    m = _bracket()
    report_match(m["SF1"], 3, 1)
    report_match(m["SF2"], 2, 0)
    errors = []

    def resolve(pk):
        try:
            with transaction.atomic():
                resolve_downstream_placeholders(Match.objects.select_for_update().get(pk=pk))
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
