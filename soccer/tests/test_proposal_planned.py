"""The proposal layer on top of rows planned ahead (#375 on #378).

A preview shows what Generate would do to the stage's pairing-pending rows, and the commit
fills exactly those rows (keeping their time, table and referees) instead of creating new
ones. Covers the knockout formats and Swiss rounds planned ahead.
"""

import datetime

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.models import StageRound, Team
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.generate import generate_fixtures, review_fixtures
from soccer.fixtures.proposal import StaleProposal
from soccer.fixtures.single_elim import plan_single_elim
from soccer.fixtures.swiss import previous_round_status
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match, MatchReferee
from soccer.referees.assignments import assign_referee
from soccer.schedule import autoplace as scheduling
from soccer.tests.calendar_moves_helpers import undone
from soccer.tests.factories import RefereeFactory, RefereeTeamConflictFactory, make_soccer_stage
from soccer.tests.scheduling_helpers import eligible_referee, open_field, slot_25
from soccer.tests.swiss_fixtures_helpers import _play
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


def _knockout_stage(league, **config):
    config = {"se_bracket_size": 8, "third_place_match": True, **config}
    return make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=6, league=league, **config)[0]


@pytest.mark.sweep
def test_the_preview_names_what_it_fills_and_commit_keeps_times_tables_and_referees(
    host_client, league
):
    """Preview then commit into planned knockout rows, on one planned bracket: each case is
    rolled back afterwards (planning and placing the bracket is most of the cost)."""
    stage = _knockout_stage(league)
    before = _scheduled_plan(stage)
    referees = {m.code: MatchReferee.objects.filter(match=m).count() for m in before.values()}
    fingerprint = review_fixtures(stage).proposal.fingerprint()

    with undone():
        proposal = review_fixtures(stage).proposal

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

        matches = generate_fixtures(stage, fingerprint=proposal.fingerprint())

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

    with undone():
        # The confirm page names the planned slots; posting fills them.
        kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev}
        url = reverse(
            "tournament:stage_generate_fixtures_confirm", kwargs={**kwargs, "pk": stage.pk}
        )
        body = host_client.get(url).content.decode()
        assert "Planned slot" in body and "Planned rows not needed" in body
        assert fingerprint in body
        response = host_client.post(url, {"fingerprint": fingerprint})
        assert response.status_code == 302
        survivors = Match.objects.filter(stage=stage, pk__in=[m.pk for m in before.values()])
        assert survivors.exists() and survivors.count() < len(before)
        assert not Match.objects.filter(stage=stage, home_placeholder__startswith="Seed ").exists()

    with undone():
        # A planned row that vanished since the preview makes it stale.
        with unlogged_writes("test data: a planned row is deleted after the preview"):
            before[next(iter(before))].delete()
        count = Match.objects.filter(stage=stage).count()

        with pytest.raises(StaleProposal):
            generate_fixtures(stage, fingerprint=fingerprint)

        assert Match.objects.filter(stage=stage).count() == count
        assert not stage.entries.filter(frozen_at__isnull=False).exists()

    with undone():
        # Changing a planned row's time after the preview is not stale.
        row = next(m for m in before.values() if m.code.endswith(":F"))
        row.scheduled_start = row.scheduled_start.replace(minute=45)
        with unlogged_writes("test data: an organizer moved the final"):
            row.save()

        generate_fixtures(stage, fingerprint=fingerprint)

        assert Match.objects.get(pk=row.pk).scheduled_start == row.scheduled_start


@pytest.mark.sweep
def test_page_playoff_and_final_third_fill_their_planned_rows():
    for knockout_format, size, teams, codes in [
        ("page_playoff", 3, 3, ["PO", "F"]),
        ("final_third", 4, 4, ["F", "3RD"]),
    ]:
        with undone():
            stage = make_soccer_stage(
                STAGE_TYPE_SINGLE_ELIM,
                entries=teams,
                se_bracket_size=size,
                knockout_format=knockout_format,
                third_place_match=True,
            )[0]
            before = _scheduled_plan(stage)
            assert [c.rpartition(":")[2] for c in before] == codes

            proposal = review_fixtures(stage).proposal
            assert proposal.fills_count == len(codes) and not proposal.dropped
            generate_fixtures(stage, fingerprint=proposal.fingerprint())

            after = {m.code: m for m in Match.objects.filter(stage=stage)}
            assert {code: _kept(m) for code, m in after.items()} == {
                code: _kept(m) for code, m in before.items()
            }
            assert any(m.home_team_id for m in after.values())

    with undone():
        # Three teams do not make a final and third-place pair: the planned rows stay.
        stage = make_soccer_stage(
            STAGE_TYPE_SINGLE_ELIM,
            entries=3,
            se_bracket_size=4,
            knockout_format="final_third",
            third_place_match=True,
        )[0]
        before = _scheduled_plan(stage)

        with pytest.raises(FixtureGenerationError, match="exactly 4 teams"):
            review_fixtures(stage)

        assert {m.code: _kept(m) for m in Match.objects.filter(stage=stage)} == {
            code: _kept(m) for code, m in before.items()
        }


def _paired_round_one(n=4, rounds=3):
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=n, swiss_rounds=rounds)
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    eligible_referee(stage.league)
    proposal = review_fixtures(stage).proposal
    # Round 1 from scratch: the proposal says it will plan the later rounds ahead.
    assert proposal.later_rounds == rounds - 1 and not proposal.planned
    generate_fixtures(stage, fingerprint=proposal.fingerprint())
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
            assert {m.home_placeholder for m in rows} == {f"Round {index} pairing"}
        assert StageRound.objects.get(stage=stage, index=2).paired_at is None
        # The next round to generate is the first one that is not paired.
        assert previous_round_status(stage, 3).state == "none"
        # Every round is placed, round 2 after the whole of round 1.
        assert not Match.objects.filter(stage=stage, scheduled_start=None).exists()
        assert min(m.scheduled_start for m in _rows(stage, 2)) >= max(
            m.scheduled_start + datetime.timedelta(minutes=25) for m in _rows(stage, 1)
        )

        # The next round's preview names the planned rows it fills.
        planned_rows = _rows(stage, 2)
        planned = {m.pk: _kept(m) for m in planned_rows}
        assert all(start for _pk, start, _field in planned.values())
        referees = MatchReferee.objects.filter(match__in=planned_rows)
        seats = set(referees.values_list("match_id", "referee_id"))
        assert seats
        total = Match.objects.filter(stage=stage).count()
        proposal = review_fixtures(stage).proposal
        assert proposal.round_index == 2 and proposal.later_rounds == 0
        assert proposal.fills_count == 3 and not proposal.dropped
        assert {m.fills for m in proposal.matches} == {m.pk for m in planned_rows}
        assert [m.code for m in proposal.matches] == [m.code for m in planned_rows]
        assert all(row["keeps"] for row in proposal.rows())

        # Committing pairs into those rows and keeps their slots.
        round_ = generate_fixtures(stage, fingerprint=proposal.fingerprint()).round

        assert round_.index == 2 and round_.paired_at is not None
        assert Match.objects.filter(stage=stage).count() == total
        after = _rows(stage, 2)
        assert {m.pk: _kept(m) for m in after} == planned
        assert set(referees.values_list("match_id", "referee_id")) == seats
        assert all(not m.is_pairing_pending for m in after)
        assert {frozenset((m.home_team_id, m.away_team_id)) for m in after} == {
            frozenset((proposal.team_at(m.home_seat).pk, proposal.team_at(m.away_seat).pk))
            for m in proposal.matches
        }
        # Round 3 is still waiting to be paired.
        assert all(m.is_pairing_pending for m in _rows(stage, 3))

    with undone():
        # Without a proposal the direct path pairs the same.
        proposal = review_fixtures(stage).proposal
        generate_fixtures(stage)
        assert {frozenset((m.home_team_id, m.away_team_id)) for m in _rows(stage, 2)} == {
            frozenset((proposal.team_at(m.home_seat).pk, proposal.team_at(m.away_seat).pk))
            for m in proposal.matches
        }

    with undone():
        # A dropout shows the surplus row in the preview and deletes it on commit.
        surplus = _rows(stage, 2)[-1]
        entry = stage.entries.order_by("-id").first()
        with unlogged_writes("test data: a team drops out"):
            entry.status = "withdrawn"
            entry.save()

        proposal = review_fixtures(stage).proposal

        assert [row.pk for row in proposal.dropped] == [surplus.pk]
        assert any(m.is_bye for m in proposal.matches)
        deletes = LogEntry.objects.filter(
            content_type__model="match", action=LogEntry.Action.DELETE
        )
        before = deletes.count()
        written = generate_fixtures(stage, fingerprint=proposal.fingerprint())
        assert len(written.deleted) == 1 and deletes.count() == before + 1
        assert not Match.objects.filter(pk=surplus.pk).exists()
        assert [m.is_bye for m in _rows(stage, 2)] == [False, False, True]  # the bye is last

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

        written = generate_fixtures(stage, keep_planned=True)

        surplus.refresh_from_db()  # not deleted: cancelled, with its time, table and referee
        assert surplus.status == Match.Status.CANCELLED
        assert _kept(surplus) == kept_slots[surplus.pk]
        assert written.deleted == [] and written.unassigned == 0
        assert MatchReferee.objects.filter(match__in=rows, referee=referee).count() == len(rows)
        assert {m.pk: _kept(m) for m in _rows(stage, 2) if m.pk in kept_slots} == kept_slots
