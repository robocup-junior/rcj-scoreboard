"""Propagating SE feeder results into dependent placeholder slots."""

import threading

import pytest
from auditlog.models import LogEntry
from django.db import connection, connections, transaction
from django.urls import reverse
from django.utils import timezone

from core.models import Stage
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from soccer.assignments import CONFLICT_UNASSIGN_EVENT, assign_referee
from soccer.fixtures import (
    FixtureGenerationError,
    generate_single_elim,
    resolve_downstream_placeholders,
)
from soccer.fixtures.resolve import winner_loser
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match, MatchReferee
from soccer.services.match_writes import resolve_downstream_placeholders_best_effort
from soccer.tests.factories import (
    MatchFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
    make_soccer_stage,
    report_match,
)
from soccer.views.schedule import stage_schedule_url
from tests.audit_guard import unlogged_writes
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


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("status", "goals", "points", "expected"),
    [
        (S.COMPLETED, (2, 2), (1, 1), None),  # draws slip in only via bulk paths
        (S.FORFEITED, (None, None), (0, 3), "away"),
        (S.FORFEITED, (None, None), (0, 0), None),
    ],
)
def test_winner_loser(status, goals, points, expected):
    """Shapes are written with ``update()`` since several are invalid for ``save()``."""
    match = MatchFactory()
    with unlogged_writes("test data: result shapes save() would refuse"):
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
    assert winner_loser(match) == want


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
        with unlogged_writes("test data: a reopened or cancelled feeder"):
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
        with unlogged_writes("test data: a feeder put back to scheduled"):
            Match.objects.filter(pk=m["SF1"].pk).update(status=S.SCHEDULED, **_CLEARED)
        with pytest.raises(FixtureGenerationError, match="reopen it first"):
            resolve_downstream_placeholders(*_fresh(m["SF1"]))

    def test_refuses_bye_feeder(self):
        sf1 = _bracket()["SF1"]
        with unlogged_writes("test data: a bye feeder"):
            Match.objects.filter(pk=sf1.pk).update(is_bye=True)
        with pytest.raises(FixtureGenerationError, match="bye feeder"):
            resolve_downstream_placeholders(*_fresh(sf1))

    def test_refuses_reported_feeder_without_a_winner(self):
        sf1 = _bracket()["SF1"]
        with unlogged_writes("test data: a reported feeder without a winner"):
            Match.objects.filter(pk=sf1.pk).update(
                status=S.COMPLETED, home_goals=2, away_goals=2, home_points=1, away_points=1
            )
        with pytest.raises(FixtureGenerationError, match="no winner could be determined"):
            resolve_downstream_placeholders(*_fresh(sf1))

    def test_tied_feeder_without_dependents_is_a_noop(self):
        match = MatchFactory()
        with unlogged_writes("test data: a completed drawn match set up directly"):
            Match.objects.filter(pk=match.pk).update(
                status=S.COMPLETED, home_goals=1, away_goals=1, home_points=1, away_points=1
            )
        assert resolve_downstream_placeholders(*_fresh(match)) == 0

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


@pytest.mark.django_db
class TestConflictedRefereeInAFilledSlot:
    """A slot that fills with a team one of the match's referees conflicts with (#382)."""

    def _referees(self, match, *names):
        tournament = match.stage.league.tournament
        return [RefereeFactory(tournament=tournament, last_name=name) for name in names]

    def test_the_conflicted_referee_is_unassigned_and_logged(self):
        m = _bracket()
        final = m["F"]
        conflicted, free = self._referees(final, "Conflicted", "Free")
        RefereeTeamConflictFactory(referee=conflicted, team=m["SF1"].home_team, reason="Private")
        assign_referee(final, conflicted)
        assign_referee(final, free, MatchReferee.Role.ASSISTANT)
        actor = UserFactory()

        report_match(m["SF1"], 3, 1)
        resolve_downstream_placeholders(m["SF1"], actor=actor)

        final.refresh_from_db()
        assert final.home_team_id == m["SF1"].home_team_id
        assert list(final.match_referees.values_list("referee_id", flat=True)) == [free.pk]
        [entry] = LogEntry.objects.get_for_model(MatchReferee).filter(action=LogEntry.Action.DELETE)
        assert entry.actor == actor
        assert entry.additional_data["event"] == CONFLICT_UNASSIGN_EVENT
        assert entry.additional_data["conflict"] == (
            f"conflict of interest with the home team ({m['SF1'].home_team.name})"
        )
        assert "Private" not in str(entry.additional_data)

    @pytest.mark.parametrize("kind", ["organization", "region"])
    def test_a_shared_affiliation_unassigns_like_a_recorded_conflict(self, kind):
        m = _bracket()
        final = m["F"]
        shared, free = self._referees(final, "Shared", "Free")
        team = m["SF1"].home_team
        field, value = (
            ("organizations", ["Alpha"])
            if kind == "organization"
            else (
                "regions",
                ["germany"],
            )
        )
        with unlogged_writes("test data"):
            setattr(team, field, value)
            team.save()
            setattr(shared, field, [value[0].upper()] if kind == "organization" else value)
            shared.save()
        assign_referee(final, shared)
        assign_referee(final, free, MatchReferee.Role.ASSISTANT)

        report_match(m["SF1"], 3, 1)
        resolve_downstream_placeholders(m["SF1"])

        assert list(final.match_referees.values_list("referee_id", flat=True)) == [free.pk]
        [entry] = LogEntry.objects.get_for_model(MatchReferee).filter(action=LogEntry.Action.DELETE)
        note = "same organization" if kind == "organization" else "same region"
        assert note in entry.additional_data["conflict"]

    def test_a_confirmed_conflict_with_the_team_already_there_stays(self):
        m = _bracket()
        final = m["F"]
        [referee] = self._referees(final, "Confirmed")
        report_match(m["SF1"], 3, 1)
        resolve_downstream_placeholders(m["SF1"])
        final.refresh_from_db()
        RefereeTeamConflictFactory(referee=referee, team=final.home_team)
        assign_referee(final, referee, confirm_conflict=True)

        report_match(m["SF2"], 2, 0)
        resolve_downstream_placeholders(m["SF2"])

        assert list(final.match_referees.values_list("referee_id", flat=True)) == [referee.pk]

    def test_the_match_then_shows_as_needing_a_referee(self, client):
        m = _bracket()
        final = m["F"]
        final.scheduled_start = timezone.now()
        final.save()
        [referee] = self._referees(final, "Conflicted")
        RefereeTeamConflictFactory(referee=referee, team=m["SF1"].home_team)
        assign_referee(final, referee)
        client.force_login(make_caller("host", final.stage.league.tournament))
        schedule = stage_schedule_url(final.stage)

        def final_row():
            body = client.get(schedule).content.decode()
            row = body[body.index(f'data-match-code="{final.code}"') :]
            return row[: row.index("</article>")]

        assert "Needs a referee" not in final_row()

        sf1 = report_match(m["SF1"], 3, 1)
        assert resolve_downstream_placeholders_best_effort(
            sf1, actor=None, expected_feeder_version=sf1.version
        )

        assert not final.match_referees.exists()
        assert "Needs a referee" in final_row()
        edit = client.get(
            reverse(
                "soccer:match_edit",
                kwargs={"slug": final.stage.league.tournament.slug, "code": final.code},
            )
        )
        assert b"Needs a referee." in edit.content


@pytest.mark.django_db
class TestPageAndFinalThirdResolve:
    def _page_playoff(self, size=4):
        stage, _ = make_soccer_stage(
            STAGE_TYPE_SINGLE_ELIM,
            entries=size,
            se_bracket_size=size,
            knockout_format="page_playoff",
            third_place_match=size == 4,
        )
        return {m.code.rpartition(":")[2]: m for m in generate_single_elim(stage)}

    def test_the_playoff_winner_goes_to_the_final_and_the_loser_to_third_place(self):
        m = self._page_playoff()
        report_match(m["PO"], 1, 2)
        assert resolve_downstream_placeholders(m["PO"]) == 2
        final, third = _fresh(m["F"], m["3RD"])
        assert final.home_team_id == m["F"].home_team_id  # the top seed waited
        assert final.away_team_id == m["PO"].away_team_id
        assert third.away_team_id == m["PO"].home_team_id
        assert third.home_team_id is not None  # seed 4 was there from the start

    def test_without_a_third_place_match_only_the_final_fills(self):
        m = self._page_playoff(3)
        report_match(m["PO"], 3, 0)
        assert resolve_downstream_placeholders(m["PO"]) == 1
        assert _fresh(m["F"])[0].away_team_id == m["PO"].home_team_id
