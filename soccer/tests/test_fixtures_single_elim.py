"""Single-elim bracket planner and generator; shared guards live in test_fixtures_dispatcher."""

import datetime

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType

from soccer.fixtures import FixtureGenerationError, generate_single_elim
from soccer.fixtures.single_elim import (
    _bracket_plan,
    bracket_round_count,
    plan_knockout,
    plan_single_elim,
)
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import MatchRefereeFactory, make_soccer_stage
from soccer.tests.scheduling_helpers import at
from tests.audit_guard import unlogged_writes


def _labels(plan):
    return [spec.label for spec in plan]


class TestBracketPlan:
    @pytest.mark.parametrize("bad_size", [0, 1, 3, 5, 6, 7, 9, 512, 1024])
    def test_rejects_unsupported_bracket_size(self, bad_size):
        with pytest.raises(ValueError, match="bracket_size must be one of"):
            _bracket_plan(t=2, bracket_size=bad_size, has_bronze=False)

    @pytest.mark.parametrize("bad_t", [0, 1, 5])
    def test_rejects_out_of_range_t(self, bad_t):
        with pytest.raises(ValueError, match=r"2 <= t <= bracket_size"):
            _bracket_plan(t=bad_t, bracket_size=4, has_bronze=False)


class TestPageAndFinalThirdPlans:
    @pytest.mark.parametrize(("t", "size"), [(2, 3), (2, 4), (5, 4), (4, 3)])
    def test_page_playoff_refuses_too_few_or_too_many_teams(self, t, size):
        with pytest.raises(ValueError, match="3 <= t <= bracket_size"):
            plan_knockout("page_playoff", t=t, bracket_size=size, has_bronze=True)

    def test_page_playoff_rounds_are_the_playoff_and_the_final(self):
        plan = plan_knockout("page_playoff", t=4, bracket_size=4, has_bronze=True)
        assert bracket_round_count(spec.label for spec in plan) == 2

    @pytest.mark.parametrize("t", [2, 3, 5])
    def test_final_and_third_place_needs_exactly_four(self, t):
        with pytest.raises(ValueError, match="t must be 4"):
            plan_knockout("final_third", t=t, bracket_size=4, has_bronze=True)


@pytest.mark.parametrize(
    ("size", "labels", "pairs"),
    [
        (4, ["SF1", "SF2"], [(1, 4), (2, 3)]),
        (8, ["QF1", "QF2", "QF3", "QF4"], [(1, 8), (2, 7), (3, 6), (4, 5)]),
        (16, [f"R16:{i}" for i in range(1, 9)], [(i, 17 - i) for i in range(1, 9)]),
    ],
)
def test_a_single_round_plays_that_round_and_never_a_final_or_third_place(size, labels, pairs):
    for has_bronze in (True, False):
        plan = plan_knockout("single_round", t=size, bracket_size=size, has_bronze=has_bronze)
        assert _labels(plan) == labels
        assert [(m.home_seed, m.away_seed) for m in plan] == pairs
        assert not any(m.home_placeholder or m.away_placeholder for m in plan)


def test_a_single_round_needs_every_team_and_a_supported_size():
    with pytest.raises(ValueError):
        plan_knockout("single_round", t=3, bracket_size=4, has_bronze=False)
    with pytest.raises(ValueError):
        plan_knockout("single_round", t=2, bracket_size=2, has_bronze=False)


def _stage(knockout_format="bracket", *, size, teams, third=True):
    stage, entries = make_soccer_stage(
        STAGE_TYPE_SINGLE_ELIM,
        entries=teams,
        se_bracket_size=size,
        knockout_format=knockout_format,
        third_place_match=third,
    )
    return stage, [entry.team for entry in entries]


def _by_label(matches):
    return {m.code.rpartition(":")[2]: m for m in matches}


@pytest.mark.django_db
def test_generating_persists_codes_teams_and_placeholders_for_every_format_and_refuses_misfits():
    for teams, message in [
        (0, "no active StageEntry"),
        (1, "at least 2 teams"),
        (5, r"5 teams.*bracket.*4"),
    ]:
        stage, _ = _stage(size=4, teams=teams)
        with pytest.raises(FixtureGenerationError, match=message):
            generate_single_elim(stage)

    # A bracket of 4: SF1, SF2, the final and the bronze match, which the stage flag decides.
    stage, teams = _stage(size=4, teams=4)
    matches = generate_single_elim(stage)
    prefix = f"{stage.league.abbrev}#{stage.order}:"
    assert [m.sequence for m in matches] == [1, 2, 3, 4]
    assert [m.code for m in matches] == [f"{prefix}{x}" for x in ("SF1", "SF2", "F", "3RD")]
    assert [(m.home_team, m.away_team) for m in matches] == [
        (teams[0], teams[3]),
        (teams[1], teams[2]),
        (None, None),
        (None, None),
    ]
    assert matches[2].home_placeholder == f"Winner of {prefix}SF1"
    assert matches[3].away_placeholder == f"Runner-up of {prefix}SF2"
    assert all(not m.is_bye and m.status == "scheduled" for m in matches)
    stage, _ = _stage(size=4, teams=4, third=False)
    assert not any(m.code.endswith(":3RD") for m in generate_single_elim(stage))

    # Byes propagate into the semi-finals.
    stage, teams = _stage(size=8, teams=6)
    by_label = _by_label(generate_single_elim(stage))
    assert set(by_label) == {"QF1", "QF2", "SF1", "SF2", "F", "3RD"}
    assert (by_label["QF1"].home_team, by_label["QF1"].away_team) == (teams[3], teams[4])
    assert (by_label["SF1"].home_team, by_label["SF1"].away_team) == (teams[0], None)
    assert by_label["SF1"].away_placeholder.endswith(":QF1")

    # A page playoff of four plays for third; of three it has two matches.
    stage, teams = _stage("page_playoff", size=4, teams=4)
    matches = generate_single_elim(stage)
    prefix = f"{stage.league.abbrev}#{stage.order}:"
    assert [m.code for m in matches] == [f"{prefix}{x}" for x in ("PO", "F", "3RD")]
    assert [(m.home_team, m.away_team) for m in matches] == [
        (teams[1], teams[2]),
        (teams[0], None),
        (teams[3], None),
    ]
    assert matches[1].away_placeholder == f"Winner of {prefix}PO"
    assert matches[2].away_placeholder == f"Runner-up of {prefix}PO"
    stage, _ = _stage("page_playoff", size=3, teams=3, third=False)
    assert list(_by_label(generate_single_elim(stage))) == ["PO", "F"]

    # Final and third place seeds both matches; a single round plays only that round.
    stage, teams = _stage("final_third", size=4, teams=4)
    matches = generate_single_elim(stage)
    assert [m.code.rpartition(":")[2] for m in matches] == ["F", "3RD"]
    assert [(m.home_team, m.away_team) for m in matches] == [
        (teams[0], teams[1]),
        (teams[2], teams[3]),
    ]
    stage, _ = _stage("single_round", size=4, teams=4, third=False)
    matches = generate_single_elim(stage)
    assert [m.code.rsplit(":", 1)[1] for m in matches] == ["SF1", "SF2"]
    seed = {e.team_id: e.seed for e in stage.entries.all()}
    assert [(seed[m.home_team_id], seed[m.away_team_id]) for m in matches] == [(1, 4), (2, 3)]

    # Teams that do not fit a format are refused with the host copy, writing nothing.
    knockout_format, size, teams, message = ("single_round", 4, 3, "needs exactly 4 teams")
    stage, _ = _stage(
        knockout_format, size=size, teams=teams, third=knockout_format != "single_round"
    )
    with pytest.raises(FixtureGenerationError, match=message):
        generate_single_elim(stage)
    assert not stage.matches.exists()


@pytest.mark.django_db
def test_generating_over_a_planned_bracket_fills_by_label_deletes_unneeded_rows_and_reports():
    stage, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=6, se_bracket_size=8)
    planned = plan_single_elim(stage)
    assert [m.code.split(":")[-1] for m in planned] == [
        "QF1",
        "QF2",
        "QF3",
        "QF4",
        "SF1",
        "SF2",
        "F",
        "3RD",
    ][: len(planned)]
    pks = {m.code.split(":")[-1]: m.pk for m in planned}
    tournament = stage.league.tournament
    by_label = {m.code.split(":")[-1]: m for m in planned}
    with unlogged_writes("test data: times and a referee on the planned rows"):
        for i, label in enumerate(("QF1", "QF2", "QF3", "QF4")):
            row = by_label[label]
            row.scheduled_start = at(tournament, 9) + datetime.timedelta(minutes=30 * i)
            row.save()
        MatchRefereeFactory(match=by_label["QF4"])

    generated = generate_single_elim(stage)

    labels = {m.code.split(":")[-1] for m in generated}
    assert labels == {"QF1", "QF2", "SF1", "SF2", "F", "3RD"}
    kept = Match.objects.filter(stage=stage)
    assert {m.code.split(":")[-1]: m.pk for m in kept if m.code.split(":")[-1] in pks} == {
        label: pks[label] for label in labels
    }
    removed = set(pks) - labels
    assert removed == {"QF3", "QF4"}  # 6 teams in 8: the first round shrinks
    assert not Match.objects.filter(pk__in=[pks[label] for label in removed]).exists()
    assert LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(Match), action=LogEntry.Action.DELETE
    ).count() == len(removed)
    assert len(generated.deleted) == 2
    assert generated.deleted[0].startswith("QF3 (") and "10:00" in generated.deleted[0]
    assert generated.deleted[1].startswith("QF4 (") and "10:30" in generated.deleted[1]
    assert "1 referee" in generated.deleted[1]
    # QF1 was Seed 1 vs Seed 8; with 6 teams it is the 4 vs 5 pairing.
    assert any(
        note.startswith("QF1 is now ") and "(was Seed 1 vs Seed 8)" in note
        for note in generated.changed
    )
    notes = generated.notes()
    assert "Planned matches deleted: QF3" in notes and "Planned matches that changed" in notes
    # The kept rows keep their time.
    assert Match.objects.get(pk=by_label["QF1"].pk).scheduled_start == at(tournament, 9)

    # Filling a full planned bracket reports nothing.
    full, _ = make_soccer_stage(STAGE_TYPE_SINGLE_ELIM, entries=8, se_bracket_size=8)
    plan_single_elim(full)
    assert generate_single_elim(full).notes() == ""
