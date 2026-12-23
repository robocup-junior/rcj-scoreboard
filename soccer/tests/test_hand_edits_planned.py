"""Hand edits (#470) applied to a proposal that fills rows planned ahead (#378).

A swap changes who sits where, never which rows are filled: the commit still writes into the
planned rows, which keep their time, table and referees.
"""

import datetime

import pytest
from django.urls import reverse

from core.models import StageRound
from soccer.fixtures import commit_proposal, generate_fixtures, plan_fixtures, review_fixtures
from soccer.fixtures.edits import FixtureEdits
from soccer.fixtures.single_elim import plan_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, STAGE_TYPE_SWISS, Match, MatchReferee
from soccer.schedule import autoplace as scheduling
from soccer.tests.calendar_moves_helpers import run_variants
from soccer.tests.factories import make_soccer_stage
from soccer.tests.scheduling_helpers import eligible_referee, open_field, slot_25
from soccer.tests.swiss_fixtures_helpers import _play

pytestmark = pytest.mark.django_db


def _kept(match):
    return (match.pk, match.scheduled_start, match.field_id)


def _setup(stage):
    tournament = stage.league.tournament
    slot_25(tournament)
    open_field(tournament, end=datetime.time(18))
    eligible_referee(stage.league)


def _planned_bracket(stage):
    _setup(stage)
    plan_single_elim(stage)
    assert scheduling.autoplace_stage(stage).unplaced == []
    return {m.code: m for m in Match.objects.filter(stage=stage)}


def _bracket(entries=6, **config):
    config = {"se_bracket_size": 8, "third_place_match": True, **config}
    return make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=entries, **config)


def _by_seed(entries):
    return {e.seed: e.team for e in entries}


def _a_swap_in_a_planned_bracket_fills_the_same_rows_with_the_swapped_teams():
    stage, entries = _bracket()
    teams = _by_seed(entries)
    before = _planned_bracket(stage)
    edits = FixtureEdits(assignment={"s3": teams[4].pk, "s4": teams[3].pk})

    result = review_fixtures(stage, edits)
    proposal = result.proposal
    filled = {m.code for m in proposal.matches if m.fills is not None}
    assert filled and not result.errors
    # The swap does not change which rows are filled or dropped.
    assert filled == {m.code for m in plan_fixtures(stage).matches if m.fills is not None}

    generate_fixtures(stage, edits=edits, fingerprint=proposal.fingerprint())

    after = {m.code: m for m in Match.objects.filter(stage=stage)}
    assert {code: _kept(after[code]) for code in filled} == {
        code: _kept(before[code]) for code in filled
    }
    # Seeds 3 and 4 swapped places: the first-round pairing at seat 3 now holds team 4.
    sat = {
        (m.home_team, m.away_team)
        for m in after.values()
        if m.home_team_id and m.away_team_id and m.code.rpartition(":")[2].startswith("QF")
    }
    assert any(teams[4] in pair for pair in sat) and any(teams[3] in pair for pair in sat)
    assert all(
        not m.is_pairing_pending
        for m in after.values()
        if m.code.rpartition(":")[2].startswith("QF")
    )
    # The swap is the entries' own order now, so a regenerate reproduces it.
    assert {e.team_id: e.seed for e in stage.entries.all()}[teams[4].pk] == 3


def _a_swap_keeps_a_planned_rows_referees():
    stage, entries = _bracket()
    teams = _by_seed(entries)
    before = _planned_bracket(stage)
    referees = {m.code: MatchReferee.objects.filter(match=m).count() for m in before.values()}
    assert any(referees.values())
    edits = FixtureEdits(assignment={"s3": teams[4].pk, "s4": teams[3].pk})
    proposal = review_fixtures(stage, edits).proposal

    generate_fixtures(stage, edits=edits, fingerprint=proposal.fingerprint())

    for m in Match.objects.filter(stage=stage):
        assert MatchReferee.objects.filter(match=m).count() == referees[m.code]


def _benching_a_team_replans_the_planned_bracket_and_drops_the_extra_rows():
    stage, entries = _bracket(entries=6)
    teams = _by_seed(entries)
    before = _planned_bracket(stage)
    unedited = plan_fixtures(stage)
    edits = FixtureEdits(bench=frozenset({teams[6].pk}))

    result = review_fixtures(stage, edits)

    # Five teams in eight leave fewer first-round rows than six did.
    assert len(result.proposal.dropped) >= len(unedited.dropped)
    generate_fixtures(stage, edits=edits, fingerprint=result.proposal.fingerprint())
    after = {m.code for m in Match.objects.filter(stage=stage)}
    assert after == {m.code for m in result.proposal.matches}
    assert after <= set(before)


def _a_swap_in_the_next_swiss_round_fills_the_planned_rows():
    stage, _ = make_soccer_stage(STAGE_TYPE_SWISS, entries=4, swiss_rounds=3)
    _setup(stage)
    commit_proposal(stage, fingerprint=plan_fixtures(stage).fingerprint())
    scheduling.autoplace_stage(stage)
    _play(StageRound.objects.get(stage=stage, index=1))
    planned = {m.pk: _kept(m) for m in Match.objects.filter(stage=stage, stage_round__index=2)}
    base = plan_fixtures(stage)
    home_of_first, away_of_second = base.matches[0].away_seat, base.matches[1].home_seat
    edits = FixtureEdits(
        assignment={
            home_of_first: base.team_at(away_of_second).pk,
            away_of_second: base.team_at(home_of_first).pk,
        }
    )

    result = review_fixtures(stage, edits)
    proposal = result.proposal
    assert not result.errors and proposal.fills_count == 2

    round_ = generate_fixtures(stage, edits=edits, fingerprint=proposal.fingerprint())

    assert round_.index == 2 and round_.paired_at is not None
    after = list(Match.objects.filter(stage=stage, stage_round__index=2))
    assert {m.pk: _kept(m) for m in after} == planned
    assert {frozenset((m.home_team_id, m.away_team_id)) for m in after} == {
        frozenset((proposal.team_at(m.home_seat).pk, proposal.team_at(m.away_seat).pk))
        for m in proposal.matches
    }
    # The swap differs from the unedited pairing.
    assert {frozenset((m.home_team_id, m.away_team_id)) for m in after} != {
        frozenset((base.team_at(m.home_seat).pk, base.team_at(m.away_seat).pk))
        for m in base.matches
    }


def _the_confirm_page_with_a_swap_posts_into_the_planned_rows(host_client, league):
    stage, entries = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM, entries=4, league=league, se_bracket_size=4, third_place_match=True
    )
    teams = _by_seed(entries)
    before = _planned_bracket(stage)
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    url = reverse("tournament:stage_generate_fixtures_confirm", kwargs=kwargs)
    swap = {"seat-s1": teams[2].pk, "seat-s2": teams[1].pk}

    shown = host_client.get(url, swap)

    assert "Planned slot" in shown.content.decode()
    preview = shown.context["plan"].preview
    response = host_client.post(url, {"fingerprint": preview.fingerprint, **swap})
    assert response.status_code == 302
    after = {m.code: m for m in Match.objects.filter(stage=stage)}
    assert {c: _kept(m) for c, m in after.items()} == {c: _kept(m) for c, m in before.items()}
    semi = next(m for c, m in after.items() if c.endswith("SF1"))
    assert semi.home_team == teams[2]


def _a_swap_posted_without_the_preview_fingerprint_is_refused(host_client, league):
    stage, entries = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM, entries=4, league=league, se_bracket_size=4, third_place_match=True
    )
    teams = _by_seed(entries)
    before = _planned_bracket(stage)
    kwargs = {"slug": stage.league.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
    url = reverse("tournament:stage_generate_fixtures_confirm", kwargs=kwargs)

    response = host_client.post(url, {"seat-s1": teams[2].pk, "seat-s2": teams[1].pk})

    assert "preview is outdated, please review again" in response.context["error_message"]
    assert {m.code: _kept(m) for m in Match.objects.filter(stage=stage)} == {
        c: _kept(m) for c, m in before.items()
    }
    assert not Match.objects.filter(stage=stage, home_team__isnull=False).exists()


def test_hand_edits_planned(host_client, league, host):
    """One world, each case a variant rolled back afterwards: building the world per test costs more than
    most cases spend checking."""
    run_variants(
        [
            _a_swap_in_a_planned_bracket_fills_the_same_rows_with_the_swapped_teams,
            _a_swap_keeps_a_planned_rows_referees,
            _benching_a_team_replans_the_planned_bracket_and_drops_the_extra_rows,
            _a_swap_in_the_next_swiss_round_fills_the_planned_rows,
            _the_confirm_page_with_a_swap_posts_into_the_planned_rows,
            _a_swap_posted_without_the_preview_fingerprint_is_refused,
        ],
        host_client=host_client,
        host=host,
        league=league,
    )
