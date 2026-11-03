"""The proposal layer: pure planners, the fingerprint, and the committed result (#375)."""

import pytest

from core.models import StageRound
from soccer.fixtures import StaleProposal, commit_proposal, generate_fixtures, plan_fixtures
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.tests.factories import make_soccer_stage

pytestmark = pytest.mark.django_db

CASES = {
    "round_robin": (STAGE_TYPE_ROUND_ROBIN, 5, {"rr_legs": 2}),
    "swiss": (STAGE_TYPE_SWISS, 5, {"swiss_rounds": 3}),
    "single_elim": (STAGE_TYPE_SINGLE_ELIM, 6, {"se_bracket_size": 8, "third_place_match": True}),
}


@pytest.fixture(params=list(CASES))
def stage(request):
    stage_type, entries, config = CASES[request.param]
    return make_soccer_stage(stage_type, entries=entries, **config)[0]


def _stored(stage):
    return [
        (m.sequence, m.code, m.home_team and m.home_team.name, m.away_team and m.away_team.name)
        # Swiss rounds planned ahead (#378) are pending rows beyond the proposal.
        for m in Match.objects.filter(stage=stage)
        .exclude(stage_round__isnull=False, stage_round__paired_at__isnull=True)
        .select_related("home_team", "away_team")
        .order_by("sequence")
    ]


def test_planning_writes_nothing(stage):
    plan_fixtures(stage)
    assert not Match.objects.filter(stage=stage).exists()
    assert not StageRound.objects.filter(stage=stage).exists()
    assert not stage.entries.filter(frozen_at__isnull=False).exists()


def test_committing_the_plan_creates_exactly_what_it_listed(stage):
    proposal = plan_fixtures(stage)
    planned = [
        (
            m.sequence,
            m.code,
            proposal.team_at(m.home_seat) and proposal.team_at(m.home_seat).name,
            proposal.team_at(m.away_seat) and proposal.team_at(m.away_seat).name,
        )
        for m in proposal.matches
    ]
    commit_proposal(stage, fingerprint=proposal.fingerprint())
    assert _stored(stage) == planned
    assert (
        stage.entries.filter(frozen_at__isnull=False).count() == 5
        if stage.stage_type != STAGE_TYPE_SINGLE_ELIM
        else True
    )


def test_fingerprint_is_stable_for_unchanged_input(stage):
    assert plan_fixtures(stage).fingerprint() == plan_fixtures(stage).fingerprint()


def test_a_changed_roster_makes_the_fingerprint_stale_and_writes_nothing(stage):
    fingerprint = plan_fixtures(stage).fingerprint()
    entry = stage.entries.order_by("pk").first()
    entry.seed = 99
    entry.save(update_fields=["seed"])
    assert plan_fixtures(stage).fingerprint() != fingerprint
    with pytest.raises(StaleProposal):
        generate_fixtures(stage, fingerprint=fingerprint)
    assert not Match.objects.filter(stage=stage).exists()
    assert not StageRound.objects.filter(stage=stage).exists()
    assert not stage.entries.filter(frozen_at__isnull=False).exists()


def test_no_fingerprint_commits_the_current_plan(stage):
    generate_fixtures(stage)
    assert Match.objects.filter(stage=stage).exists()


def test_planning_is_deterministic_across_runs(stage):
    first = [(m.code, m.home_seat, m.away_seat) for m in plan_fixtures(stage).matches]
    second = [(m.code, m.home_seat, m.away_seat) for m in plan_fixtures(stage).matches]
    assert first == second


# One planner test per knockout format (#437/#438 merged under the proposal layer).
FORMATS = {
    "page_playoff_3": ("page_playoff", 3, 3, False, ["PO", "F"]),
    "page_playoff_4": ("page_playoff", 4, 4, True, ["PO", "F", "3RD"]),
    "final_third": ("final_third", 4, 4, True, ["F", "3RD"]),
}


def _format_stage(case):
    knockout_format, size, teams, third, _ = FORMATS[case]
    return make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM,
        entries=teams,
        se_bracket_size=size,
        knockout_format=knockout_format,
        third_place_match=third,
    )[0]


@pytest.mark.parametrize("case", list(FORMATS))
def test_each_knockout_format_previews_what_it_commits(case):
    stage = _format_stage(case)
    proposal = plan_fixtures(stage)
    assert [m.code.rpartition(":")[2] for m in proposal.matches] == FORMATS[case][4]
    planned = [
        (m.code, proposal.team_at(m.home_seat), proposal.team_at(m.away_seat))
        for m in proposal.matches
    ]
    committed = commit_proposal(stage, fingerprint=proposal.fingerprint())
    assert planned == [(m.code, m.home_team, m.away_team) for m in committed]
    assert [m.home_placeholder for m in proposal.matches] == [m.home_placeholder for m in committed]
    assert [m.away_placeholder for m in proposal.matches] == [m.away_placeholder for m in committed]


def test_page_playoff_sections_are_named():
    proposal = plan_fixtures(_format_stage("page_playoff_4"))
    assert [m.section for m in proposal.matches] == ["Play-off", "Final", "Third place"]


def test_final_and_third_sections_and_seats():
    proposal = plan_fixtures(_format_stage("final_third"))
    assert [m.section for m in proposal.matches] == ["Final", "Third place"]
    assert [(m.home_seat, m.away_seat) for m in proposal.matches] == [("s1", "s2"), ("s3", "s4")]


@pytest.mark.parametrize(
    ("knockout_format", "size", "teams", "message"),
    [
        ("page_playoff", 3, 2, "page playoff needs at least 3 teams"),
        ("final_third", 4, 3, "needs exactly 4 teams"),
    ],
)
def test_the_preview_planner_refuses_teams_that_do_not_fit_the_format(
    knockout_format, size, teams, message
):
    from soccer.fixtures import FixtureGenerationError

    stage = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM,
        entries=teams,
        se_bracket_size=size,
        knockout_format=knockout_format,
        third_place_match=True,
    )[0]
    with pytest.raises(FixtureGenerationError, match=message):
        plan_fixtures(stage)
