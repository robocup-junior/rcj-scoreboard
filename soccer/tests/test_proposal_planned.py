"""The proposal layer on top of rows planned ahead (#375 on #378).

A preview shows what Generate would do to the stage's pairing-pending rows, and the commit
fills exactly those rows (keeping their time, table and referees) instead of creating new
ones. Covers the knockout formats and Swiss rounds planned ahead.
"""

import datetime

import pytest
from django.urls import reverse

from core.models import StageRound, Team
from soccer.fixtures import (
    FixtureGenerationError,
    StaleProposal,
    commit_proposal,
    generate_swiss_round,
    plan_fixtures,
)
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match, MatchReferee
from soccer.referees.assignments import assign_referee
from soccer.schedule import autoplace as scheduling
from soccer.tests.factories import RefereeFactory, RefereeTeamConflictFactory, make_soccer_stage
from soccer.tests.scheduling_helpers import eligible_referee, open_field, slot_25
from soccer.tests.test_swiss_fixtures import _play
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


def _scheduled_plan(stage):
    """Plan the knockout ahead and place its rows, so they have times, tables and referees."""
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    eligible_referee(stage.league)
    plan_single_elim(stage)
    report = scheduling.autoplace_stage(stage)
    assert report.unplaced == [], report.unplaced
    return {m.code: m for m in Match.objects.filter(stage=stage).select_related("field")}


def _kept(match):
    return (match.pk, match.scheduled_start, match.field_id)


def _rows(stage, index):
    return list(Match.objects.filter(stage=stage, stage_round__index=index).order_by("sequence"))


class TestPreviewThenCommitIntoPlannedKnockoutRows:
    def _stage(self, **config):
        config = {"se_bracket_size": 8, "third_place_match": True, **config}
        return make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=6, **config)[0]

    def test_the_preview_names_the_rows_it_fills_and_the_rows_it_deletes(self):
        stage = self._stage()
        before = _scheduled_plan(stage)

        proposal = plan_fixtures(stage)

        filled = {m.code for m in proposal.matches if m.fills is not None}
        dropped = {row.code for row in proposal.dropped}
        assert filled | dropped == set(before)
        assert filled and dropped and not filled & dropped
        assert proposal.fills_count == len(filled)
        # Each filled row tells the host what it keeps.
        by_code = {row["code"]: row for row in proposal.rows()}
        assert all(by_code[code]["keeps"] for code in filled)
        # Previewing writes nothing.
        assert {m.code: _kept(m) for m in Match.objects.filter(stage=stage)} == {
            code: _kept(m) for code, m in before.items()
        }

    def test_committing_fills_the_planned_rows_and_keeps_times_tables_and_referees(self):
        stage = self._stage()
        before = _scheduled_plan(stage)
        referees = {m.code: MatchReferee.objects.filter(match=m).count() for m in before.values()}
        proposal = plan_fixtures(stage)
        filled = {m.code for m in proposal.matches if m.fills is not None}
        dropped = {row.code for row in proposal.dropped}

        matches = commit_proposal(stage, fingerprint=proposal.fingerprint())

        after = {m.code: m for m in Match.objects.filter(stage=stage)}
        assert set(after) == {m.code for m in proposal.matches}
        # No new rows for what was planned: the same primary keys, times and tables.
        assert {code: _kept(after[code]) for code in filled} == {
            code: _kept(before[code]) for code in filled
        }
        assert {m.pk for m in matches} == {before[code].pk for code in filled}
        assert not Match.objects.filter(pk__in=[before[code].pk for code in dropped]).exists()
        for code in filled:
            assert MatchReferee.objects.filter(match=after[code]).count() == referees[code]
        # The seeds went into the first-round rows exactly as previewed.
        first_round = [m for m in proposal.matches if m.home_seat and m.away_seat]
        for planned in first_round:
            row = after[planned.code]
            assert row.home_team == proposal.team_at(planned.home_seat)
            assert row.away_team == proposal.team_at(planned.away_seat)
            assert not row.is_pairing_pending
        assert matches.deleted and not matches.needs_slot

    def test_a_planned_row_that_vanished_since_the_preview_makes_it_stale(self):
        stage = self._stage()
        before = _scheduled_plan(stage)
        fingerprint = plan_fixtures(stage).fingerprint()
        with unlogged_writes("test data: a planned row is deleted after the preview"):
            before[next(iter(before))].delete()
        count = Match.objects.filter(stage=stage).count()

        with pytest.raises(StaleProposal):
            commit_proposal(stage, fingerprint=fingerprint)

        assert Match.objects.filter(stage=stage).count() == count
        assert not stage.entries.filter(frozen_at__isnull=False).exists()

    def test_changing_a_planned_rows_time_after_the_preview_is_not_stale(self):
        stage = self._stage()
        before = _scheduled_plan(stage)
        fingerprint = plan_fixtures(stage).fingerprint()
        row = next(m for m in before.values() if m.code.endswith(":F"))
        row.scheduled_start = row.scheduled_start.replace(minute=45)
        with unlogged_writes("test data: an organizer moved the final"):
            row.save()

        commit_proposal(stage, fingerprint=fingerprint)

        assert Match.objects.get(pk=row.pk).scheduled_start == row.scheduled_start

    def test_the_confirm_page_shows_the_planned_slots_and_posting_fills_them(
        self, host_client, league
    ):
        stage = make_soccer_stage(
            STAGE_TYPE_SINGLE_ELIM,
            entries=6,
            league=league,
            se_bracket_size=8,
            third_place_match=True,
        )[0]
        before = _scheduled_plan(stage)
        kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
        url = reverse(
            "tournament:stage_generate_fixtures_confirm", kwargs={**kwargs, "pk": stage.pk}
        )

        body = host_client.get(url).content.decode()

        assert "Planned slot" in body and "Planned rows not needed" in body
        fingerprint = plan_fixtures(stage).fingerprint()
        assert fingerprint in body
        response = host_client.post(url, {"fingerprint": fingerprint})
        assert response.status_code == 302
        survivors = Match.objects.filter(stage=stage, pk__in=[m.pk for m in before.values()])
        assert survivors.exists() and survivors.count() < len(before)
        assert not Match.objects.filter(stage=stage, home_placeholder__startswith="Seed ").exists()

    @pytest.mark.parametrize(
        ("knockout_format", "size", "teams", "codes"),
        [
            ("page_playoff", 4, 4, ["PO", "F", "3RD"]),
            ("page_playoff", 3, 3, ["PO", "F"]),
            ("final_third", 4, 4, ["F", "3RD"]),
        ],
    )
    def test_page_playoff_and_final_third_fill_their_planned_rows(
        self, knockout_format, size, teams, codes
    ):
        stage = make_soccer_stage(
            STAGE_TYPE_SINGLE_ELIM,
            entries=teams,
            se_bracket_size=size,
            knockout_format=knockout_format,
            third_place_match=True,
        )[0]
        before = _scheduled_plan(stage)
        assert [c.rpartition(":")[2] for c in before] == codes

        proposal = plan_fixtures(stage)
        assert proposal.fills_count == len(codes) and not proposal.dropped
        commit_proposal(stage, fingerprint=proposal.fingerprint())

        after = {m.code: m for m in Match.objects.filter(stage=stage)}
        assert {code: _kept(m) for code, m in after.items()} == {
            code: _kept(m) for code, m in before.items()
        }
        assert any(m.home_team_id for m in after.values())

    def test_final_third_with_the_wrong_team_count_leaves_the_planned_rows_alone(self):
        stage = make_soccer_stage(
            STAGE_TYPE_SINGLE_ELIM,
            entries=3,
            se_bracket_size=4,
            knockout_format="final_third",
            third_place_match=True,
        )[0]
        before = _scheduled_plan(stage)

        with pytest.raises(FixtureGenerationError, match="exactly 4 teams"):
            plan_fixtures(stage)

        assert {m.code: _kept(m) for m in Match.objects.filter(stage=stage)} == {
            code: _kept(m) for code, m in before.items()
        }


class TestSwissWithPlannedRoundsThroughTheProposal:
    def _paired_round_one(self, n=4, rounds=3):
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

    def test_round_one_through_the_proposal_plans_the_later_rounds(self):
        stage = self._paired_round_one()

        for index in (2, 3):
            rows = _rows(stage, index)
            assert len(rows) == 2 and all(m.is_pairing_pending for m in rows)
        assert StageRound.objects.get(stage=stage, index=2).paired_at is None

    def test_the_next_round_previews_the_planned_rows_it_fills(self):
        stage = self._paired_round_one()
        planned = _rows(stage, 2)

        proposal = plan_fixtures(stage)

        assert proposal.round_index == 2 and proposal.later_rounds == 0
        assert proposal.fills_count == 2 and not proposal.dropped
        assert {m.fills for m in proposal.matches} == {m.pk for m in planned}
        assert [m.code for m in proposal.matches] == [m.code for m in planned]
        assert all(row["keeps"] for row in proposal.rows())

    def test_committing_pairs_into_the_planned_rows_and_keeps_their_slots(self):
        stage = self._paired_round_one()
        planned = {m.pk: _kept(m) for m in _rows(stage, 2)}
        assert all(start for _pk, start, _field in planned.values())
        total = Match.objects.filter(stage=stage).count()
        proposal = plan_fixtures(stage)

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

    def test_a_dropout_shows_the_surplus_row_in_the_preview_and_deletes_it_on_commit(self):
        stage = self._paired_round_one(n=6)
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

    def test_the_proposal_path_and_the_direct_path_pair_the_same(self):
        via_proposal = self._paired_round_one()
        direct = self._paired_round_one()

        # Same teams are not shared across stages, so compare by seed position.
        def pairing(stage, committed):
            seeds = {e.team_id: e.seed for e in stage.entries.all()}
            return sorted(
                tuple(sorted((seeds[m.home_team_id], seeds[m.away_team_id]))) for m in committed
            )

        proposal = plan_fixtures(via_proposal)
        commit_proposal(via_proposal, fingerprint=proposal.fingerprint())
        generate_swiss_round(direct)

        assert pairing(via_proposal, _rows(via_proposal, 2)) == pairing(direct, _rows(direct, 2))

    def test_v1_5_the_automatic_round_keeps_surplus_rows_and_referees(self):
        stage = self._paired_round_one(n=6)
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
