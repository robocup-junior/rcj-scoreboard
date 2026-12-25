"""The proposal layer: pure planners, the fingerprint, and the committed result (#375)."""

import pytest

from core.models import StageRound
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.generate import generate_fixtures, review_fixtures
from soccer.fixtures.proposal import StaleProposal
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.tests.factories import make_soccer_stage

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

CASES = {
    "round_robin": (STAGE_TYPE_ROUND_ROBIN, 5, {"rr_legs": 2}),
    "swiss": (STAGE_TYPE_SWISS, 5, {"swiss_rounds": 3}),
    "single_elim": (STAGE_TYPE_SINGLE_ELIM, 6, {"se_bracket_size": 8, "third_place_match": True}),
}


def _stored(stage):
    return [
        (m.sequence, m.code, m.home_team and m.home_team.name, m.away_team and m.away_team.name)
        # Swiss rounds planned ahead (#378) are pending rows beyond the proposal.
        for m in Match.objects.filter(stage=stage)
        .exclude(stage_round__isnull=False, stage_round__paired_at__isnull=True)
        .select_related("home_team", "away_team")
        .order_by("sequence")
    ]


@pytest.mark.parametrize("case", list(CASES))
def test_planning_writes_nothing_the_fingerprint_guards_the_roster_and_committing_creates_the_plan(
    case,
):
    stage_type, entries, config = CASES[case]
    stage = make_soccer_stage(stage_type, entries=entries, **config)[0]

    def untouched():
        assert not Match.objects.filter(stage=stage).exists()
        assert not StageRound.objects.filter(stage=stage).exists()
        assert not stage.entries.filter(frozen_at__isnull=False).exists()

    review_fixtures(stage)
    untouched()
    fingerprint = review_fixtures(stage).proposal.fingerprint()
    assert (
        fingerprint == review_fixtures(stage).proposal.fingerprint()
    )  # stable for unchanged input

    # A changed roster makes the fingerprint stale and writes nothing.
    entry = stage.entries.order_by("pk").first()
    entry.seed = 99
    entry.save(update_fields=["seed"])
    assert review_fixtures(stage).proposal.fingerprint() != fingerprint
    with pytest.raises(StaleProposal):
        generate_fixtures(stage, fingerprint=fingerprint)
    untouched()

    # Committing the plan creates exactly what it listed.
    proposal = review_fixtures(stage).proposal
    planned = [
        (
            m.sequence,
            m.code,
            proposal.team_at(m.home_seat) and proposal.team_at(m.home_seat).name,
            proposal.team_at(m.away_seat) and proposal.team_at(m.away_seat).name,
        )
        for m in proposal.matches
    ]
    generate_fixtures(stage, fingerprint=proposal.fingerprint())
    assert _stored(stage) == planned
    if stage_type != STAGE_TYPE_SINGLE_ELIM:
        assert stage.entries.filter(frozen_at__isnull=False).count() == 5


# One planner test per knockout format (#437/#438 merged under the proposal layer).
FORMATS = {
    "page_playoff_3": ("page_playoff", 3, 3, False, ["PO", "F"]),
    "page_playoff_4": ("page_playoff", 4, 4, True, ["PO", "F", "3RD"]),
    "final_third": ("final_third", 4, 4, True, ["F", "3RD"]),
}


def _format_stage(knockout_format, size, teams, third):
    return make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM,
        entries=teams,
        se_bracket_size=size,
        knockout_format=knockout_format,
        third_place_match=third,
    )[0]


def test_each_knockout_format_previews_what_it_commits_and_refuses_teams_that_do_not_fit():
    for case, (knockout_format, size, teams, third, labels) in FORMATS.items():
        stage = _format_stage(knockout_format, size, teams, third)
        proposal = review_fixtures(stage).proposal
        assert [m.code.rpartition(":")[2] for m in proposal.matches] == labels, case
        planned = [
            (m.code, proposal.team_at(m.home_seat), proposal.team_at(m.away_seat))
            for m in proposal.matches
        ]
        committed = generate_fixtures(stage, fingerprint=proposal.fingerprint())
        assert planned == [(m.code, m.home_team, m.away_team) for m in committed], case
        assert [m.home_placeholder for m in proposal.matches] == [
            m.home_placeholder for m in committed
        ]
        assert [m.away_placeholder for m in proposal.matches] == [
            m.away_placeholder for m in committed
        ]
        if case == "page_playoff_4":
            assert [m.section for m in proposal.matches] == ["Play-off", "Final", "Third place"]
        if case == "final_third":
            assert [m.section for m in proposal.matches] == ["Final", "Third place"]
            assert [(m.home_seat, m.away_seat) for m in proposal.matches] == [
                ("s1", "s2"),
                ("s3", "s4"),
            ]

    for knockout_format, size, teams, message in [
        ("page_playoff", 3, 2, "page playoff needs at least 3 teams"),
        ("final_third", 4, 3, "needs exactly 4 teams"),
    ]:
        stage = _format_stage(knockout_format, size, teams, True)
        with pytest.raises(FixtureGenerationError, match=message):
            review_fixtures(stage)
