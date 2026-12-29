"""The proposal layer on top of rows planned ahead (#375 on #378).

A preview shows what Generate would do to the stage's pairing-pending rows, and the commit
fills exactly those rows (keeping their time, table and referees) instead of creating new
ones. Covers the knockout formats and Swiss rounds planned ahead.
"""

import datetime

import pytest

from core.models import StageRound, Team
from soccer.fixtures import (
    commit_proposal,
    generate_swiss_round,
    plan_fixtures,
)
from soccer.models import STAGE_TYPE_SWISS, Match, MatchReferee
from soccer.referees.assignments import assign_referee
from soccer.schedule import autoplace as scheduling
from soccer.tests.calendar_moves_helpers import undone
from soccer.tests.factories import RefereeFactory, RefereeTeamConflictFactory, make_soccer_stage
from soccer.tests.scheduling_helpers import eligible_referee, open_field, slot_25
from soccer.tests.swiss_fixtures_helpers import _play
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _kept(match):
    return (match.pk, match.scheduled_start, match.field_id)


def _rows(stage, index):
    return list(Match.objects.filter(stage=stage, stage_round__index=index).order_by("sequence"))


def _paired_round_one(n=4, rounds=3):
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=n, swiss_rounds=rounds)
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    eligible_referee(stage.league)
    proposal = plan_fixtures(stage)
    # Round 1 from scratch: the proposal says it will plan the later rounds ahead.
    assert proposal.later_rounds == rounds - 1 and not proposal.planned
    commit_proposal(stage, fingerprint=proposal.fingerprint())
    scheduling.autoplace_stage(stage)
    _play(StageRound.objects.get(stage=stage, index=1))
    return stage


def test_swiss_rounds_planned_ahead_are_filled_by_the_proposal():
    """Six teams, round one played; each case below is rolled back afterwards."""
    stage = _paired_round_one(n=6)
    with undone():
        # Round 1 through the proposal planned rounds 2 and 3 ahead.
        for index in (2, 3):
            rows = _rows(stage, index)
            assert len(rows) == 3 and all(m.is_pairing_pending for m in rows)
        assert StageRound.objects.get(stage=stage, index=2).paired_at is None

        # The next round's preview names the planned rows it fills.
        planned_rows = _rows(stage, 2)
        planned = {m.pk: _kept(m) for m in planned_rows}
        assert all(start for _pk, start, _field in planned.values())
        total = Match.objects.filter(stage=stage).count()
        proposal = plan_fixtures(stage)
        assert proposal.round_index == 2 and proposal.later_rounds == 0
        assert proposal.fills_count == 3 and not proposal.dropped
        assert {m.fills for m in proposal.matches} == {m.pk for m in planned_rows}
        assert [m.code for m in proposal.matches] == [m.code for m in planned_rows]
        assert all(row["keeps"] for row in proposal.rows())

        # Committing pairs into those rows and keeps their slots.
        round_ = commit_proposal(stage, fingerprint=proposal.fingerprint())

        assert round_.index == 2 and round_.paired_at is not None
        assert Match.objects.filter(stage=stage).count() == total
        after = _rows(stage, 2)
        assert {m.pk: _kept(m) for m in after} == planned
        assert all(not m.is_pairing_pending for m in after)
        assert {frozenset((m.home_team_id, m.away_team_id)) for m in after} == {
            frozenset((proposal.team_at(m.home_seat).pk, proposal.team_at(m.away_seat).pk))
            for m in proposal.matches
        }
        # Round 3 is still waiting to be paired.
        assert all(m.is_pairing_pending for m in _rows(stage, 3))

    with undone():
        # A dropout shows the surplus row in the preview and deletes it on commit.
        surplus = _rows(stage, 2)[-1]
        entry = stage.entries.order_by("-id").first()
        with unlogged_writes("test data: a team drops out"):
            entry.status = "withdrawn"
            entry.save()

        proposal = plan_fixtures(stage)

        assert [row.pk for row in proposal.dropped] == [surplus.pk]
        assert any(m.is_bye for m in proposal.matches)
        commit_proposal(stage, fingerprint=proposal.fingerprint())
        assert not Match.objects.filter(pk=surplus.pk).exists()

    with undone():
        # The automatic round keeps surplus rows and referees (v1.5).
        rows = _rows(stage, 2)
        surplus = rows[-1]
        kept_slots = {m.pk: _kept(m) for m in rows}
        referee = RefereeFactory(tournament=stage.league.tournament, person__last_name="Conflicted")
        for team in Team.objects.filter(league=stage.league):
            RefereeTeamConflictFactory(referee=referee, team=team, reason="Private")
        for match in rows:
            assign_referee(match, referee)
        entry = stage.entries.order_by("-id").first()
        with unlogged_writes("test data: a team drops out"):
            entry.status = "withdrawn"
            entry.save()

        round_ = generate_swiss_round(stage, keep_planned=True)

        surplus.refresh_from_db()  # not deleted: cancelled, with its time, table and referee
        assert surplus.status == Match.Status.CANCELLED
        assert _kept(surplus) == kept_slots[surplus.pk]
        assert round_._kept_row_count == 1 and round_._deleted_row_count == 0
        assert round_._unassigned_referee_count == 0
        assert MatchReferee.objects.filter(match__in=rows, referee=referee).count() == len(rows)
        assert {m.pk: _kept(m) for m in _rows(stage, 2) if m.pk in kept_slots} == kept_slots
