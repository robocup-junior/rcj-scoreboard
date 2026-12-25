"""Single-elim bracket planner and generator; shared guards live in test_fixtures_dispatcher."""

import datetime
from collections import Counter

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType

from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.generate import generate_fixtures
from soccer.fixtures.rounds import round_count, round_of
from soccer.fixtures.single_elim import MatchSpec, plan_knockout, plan_single_elim
from soccer.models import STAGE_TYPE_SINGLE_ELIM, SUPPORTED_SE_BRACKET_SIZES, Match
from soccer.tests.factories import MatchRefereeFactory, make_soccer_stage
from soccer.tests.scheduling_helpers import at
from tests.audit_guard import unlogged_writes


def _labels(plan):
    return [spec.label for spec in plan]


def _seeds(plan):
    return [(spec.home_seed, spec.away_seed) for spec in plan]


@pytest.mark.parametrize(
    "label, code",
    [("F", "F"), ("3RD", "3RD"), ("PO", "PO"), ("SF2", "SF"), ("R16:3", "R16")]
    # An import numbers its matches, and a code can be typed by hand.
    + [(label, None) for label in ("145", "F1", "R", "")],
)
def test_round_of_knows_the_rounds_and_nothing_else(label, code):
    found = round_of(label)
    assert (found and found.code) == code


class TestBracketPlan:
    @pytest.mark.sweep
    def test_final_only(self):
        assert plan_knockout("bracket", t=2, bracket_size=2, has_bronze=False) == [
            MatchSpec(1, "F", 1, 2, "", "")
        ]

    @pytest.mark.sweep
    @pytest.mark.parametrize(
        ("t", "size", "labels", "seeds"),
        [
            (2, 2, ["F"], [(1, 2)]),  # no semis, so no bronze
            (4, 4, ["SF1", "SF2", "F", "3RD"], [(1, 4), (2, 3), (None, None), (None, None)]),
            (
                8,
                8,
                ["QF1", "QF2", "QF3", "QF4", "SF1", "SF2", "F", "3RD"],
                [(1, 8), (4, 5), (2, 7), (3, 6)] + [(None, None)] * 4,
            ),
            # Virtual seats: the real side advances without a row; SE renumbers labels.
            (3, 4, ["SF1", "F"], [(2, 3), (1, None)]),
            (2, 4, ["F"], [(1, 2)]),
            (
                5,
                8,
                ["QF1", "SF1", "SF2", "F", "3RD"],
                [(4, 5), (1, None), (2, 3)] + [(None, None)] * 2,
            ),
        ],
    )
    def test_labels_and_seeds_with_bronze(self, t, size, labels, seeds):
        plan = plan_knockout("bracket", t=t, bracket_size=size, has_bronze=True)
        assert _labels(plan) == labels
        assert _seeds(plan) == seeds

    @pytest.mark.sweep
    def test_b8_t6_placeholders(self):
        plan = plan_knockout("bracket", t=6, bracket_size=8, has_bronze=True, code_prefix="LW#2:")
        assert _labels(plan) == ["QF1", "QF2", "SF1", "SF2", "F", "3RD"]
        assert _seeds(plan)[:4] == [(4, 5), (3, 6), (1, None), (2, None)]
        assert [(s.home_placeholder, s.away_placeholder) for s in plan] == [
            ("", ""),
            ("", ""),
            ("", "Winner of LW#2:QF1"),
            ("", "Winner of LW#2:QF2"),
            ("Winner of LW#2:SF1", "Winner of LW#2:SF2"),
            ("Runner-up of LW#2:SF1", "Runner-up of LW#2:SF2"),
        ]

    @pytest.mark.sweep
    def test_b8_semis_are_fed_by_bracket_halves(self):
        plan = plan_knockout("bracket", t=8, bracket_size=8, has_bronze=False, code_prefix="X:")
        assert [(s.home_placeholder, s.away_placeholder) for s in plan[4:6]] == [
            ("Winner of X:QF1", "Winner of X:QF2"),
            ("Winner of X:QF3", "Winner of X:QF4"),
        ]

    @pytest.mark.sweep
    def test_b16_full_bracket(self):
        plan = plan_knockout("bracket", t=16, bracket_size=16, has_bronze=False)
        assert _labels(plan) == [
            *[f"R16:{i}" for i in range(1, 9)],
            *["QF1", "QF2", "QF3", "QF4", "SF1", "SF2", "F"],
        ]
        assert _seeds(plan)[:8] == [
            (1, 16),
            (8, 9),
            (4, 13),
            (5, 12),
            (2, 15),
            (7, 10),
            (3, 14),
            (6, 11),
        ]

    @pytest.mark.sweep
    def test_b16_t10_keeps_every_qf_row(self):
        labels = _labels(plan_knockout("bracket", t=10, bracket_size=16, has_bronze=False))
        assert labels == ["R16:1", "R16:2", "QF1", "QF2", "QF3", "QF4", "SF1", "SF2", "F"]

    @pytest.mark.parametrize("bad_size", [0, 1, 3, 5, 6, 7, 9, 512, 1024])
    def test_rejects_unsupported_bracket_size(self, bad_size):
        with pytest.raises(FixtureGenerationError, match="is not in"):
            plan_knockout("bracket", t=2, bracket_size=bad_size, has_bronze=False)

    @pytest.mark.parametrize("bad_t", [0, 1, 5])
    def test_rejects_out_of_range_t(self, bad_t):
        with pytest.raises(FixtureGenerationError, match="teams"):
            plan_knockout("bracket", t=bad_t, bracket_size=4, has_bronze=False)


@pytest.mark.sweep
@pytest.mark.parametrize(
    "size",
    [
        pytest.param(size, marks=pytest.mark.sweep) if size >= 64 else size
        for size in SUPPORTED_SE_BRACKET_SIZES
    ],
)
def test_bracket_plan_invariants_for_every_team_count(size):
    for t in range(2, size + 1):
        for has_bronze in (False, True):
            plan = plan_knockout(
                "bracket", t=t, bracket_size=size, has_bronze=has_bronze, code_prefix="X:"
            )
            where = f"B={size} T={t} bronze={has_bronze}"
            seeds = Counter(s for spec in plan for s in (spec.home_seed, spec.away_seed) if s)
            assert seeds == Counter(range(1, t + 1)), where
            labels = _labels(plan)
            assert len(labels) == len(set(labels)), where
            assert [spec.sequence for spec in plan] == list(range(1, len(plan) + 1)), where
            emitted = set()
            for spec in plan:
                for placeholder in filter(None, (spec.home_placeholder, spec.away_placeholder)):
                    prefix, _, code = placeholder.partition(" of ")
                    assert prefix in ("Winner", "Runner-up"), where
                    assert code in emitted, f"{where}: {spec.label} forward-references {code}"
                emitted.add(f"X:{spec.label}")
            has_both_semis = {"SF1", "SF2"} <= set(labels)
            assert ("3RD" in labels) == (has_bronze and has_both_semis), where
        if size > 2:
            full = plan_knockout("bracket", t=size, bracket_size=size, has_bronze=False)
            first_round = full[: size // 2]
            assert all(s.home_seed + s.away_seed == size + 1 for s in first_round)


class TestPageAndFinalThirdPlans:
    @pytest.mark.sweep
    def test_page_playoff_with_four_teams_plays_for_third(self):
        plan = plan_knockout(
            "page_playoff", t=4, bracket_size=4, has_bronze=True, code_prefix="PP#2:"
        )
        assert plan == [
            MatchSpec(1, "PO", 2, 3, "", ""),
            MatchSpec(2, "F", 1, None, "", "Winner of PP#2:PO"),
            MatchSpec(3, "3RD", 4, None, "", "Runner-up of PP#2:PO"),
        ]

    @pytest.mark.sweep
    def test_page_playoff_with_three_teams_has_no_third_place_match(self):
        plan = plan_knockout("page_playoff", t=3, bracket_size=3, has_bronze=False)
        assert _labels(plan) == ["PO", "F"]
        assert _seeds(plan) == [(2, 3), (1, None)]

    @pytest.mark.sweep
    def test_three_teams_in_a_four_page_playoff_emit_no_third_place_match(self):
        assert _labels(plan_knockout("page_playoff", t=3, bracket_size=4, has_bronze=True)) == [
            "PO",
            "F",
        ]

    @pytest.mark.parametrize(("t", "size"), [(2, 3), (2, 4), (5, 4), (4, 3)])
    def test_page_playoff_refuses_too_few_or_too_many_teams(self, t, size):
        with pytest.raises(FixtureGenerationError, match=r"at least 3 teams|teams exceed"):
            plan_knockout("page_playoff", t=t, bracket_size=size, has_bronze=True)

    def test_page_playoff_rounds_are_the_playoff_and_the_final(self):
        plan = plan_knockout("page_playoff", t=4, bracket_size=4, has_bronze=True)
        assert round_count(spec.label for spec in plan) == 2

    @pytest.mark.sweep
    def test_final_and_third_place_pairs_1v2_and_3v4(self):
        plan = plan_knockout("final_third", t=4, bracket_size=4, has_bronze=True)
        assert plan == [MatchSpec(1, "F", 1, 2, "", ""), MatchSpec(2, "3RD", 3, 4, "", "")]
        assert round_count(spec.label for spec in plan) == 1

    @pytest.mark.parametrize("t", [2, 3, 5])
    def test_final_and_third_place_needs_exactly_four(self, t):
        with pytest.raises(FixtureGenerationError, match=r"exactly 4 teams|teams exceed"):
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
    with pytest.raises(FixtureGenerationError):
        plan_knockout("single_round", t=3, bracket_size=4, has_bronze=False)
    with pytest.raises(FixtureGenerationError):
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
        (0, "No active teams"),
        (1, "at least 2 teams"),
        (5, "5 teams exceed Bracket of 4"),
    ]:
        stage, _ = _stage(size=4, teams=teams)
        with pytest.raises(FixtureGenerationError, match=message):
            generate_fixtures(stage)

    # A bracket of 4: SF1, SF2, the final and the bronze match, which the stage flag decides.
    stage, teams = _stage(size=4, teams=4)
    matches = generate_fixtures(stage)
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
    assert not any(m.code.endswith(":3RD") for m in generate_fixtures(stage))

    # Byes propagate into the semi-finals.
    stage, teams = _stage(size=8, teams=6)
    by_label = _by_label(generate_fixtures(stage))
    assert set(by_label) == {"QF1", "QF2", "SF1", "SF2", "F", "3RD"}
    assert (by_label["QF1"].home_team, by_label["QF1"].away_team) == (teams[3], teams[4])
    assert (by_label["SF1"].home_team, by_label["SF1"].away_team) == (teams[0], None)
    assert by_label["SF1"].away_placeholder.endswith(":QF1")

    # A page playoff of four plays for third; of three it has two matches.
    stage, teams = _stage("page_playoff", size=4, teams=4)
    matches = generate_fixtures(stage)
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
    assert list(_by_label(generate_fixtures(stage))) == ["PO", "F"]

    # Final and third place seeds both matches; a single round plays only that round.
    stage, teams = _stage("final_third", size=4, teams=4)
    matches = generate_fixtures(stage)
    assert [m.code.rpartition(":")[2] for m in matches] == ["F", "3RD"]
    assert [(m.home_team, m.away_team) for m in matches] == [
        (teams[0], teams[1]),
        (teams[2], teams[3]),
    ]
    stage, _ = _stage("single_round", size=4, teams=4, third=False)
    matches = generate_fixtures(stage)
    assert [m.code.rsplit(":", 1)[1] for m in matches] == ["SF1", "SF2"]
    seed = {e.team_id: e.seed for e in stage.entries.all()}
    assert [(seed[m.home_team_id], seed[m.away_team_id]) for m in matches] == [(1, 4), (2, 3)]

    # Teams that do not fit a format are refused with the host copy, writing nothing.
    knockout_format, size, teams, message = ("single_round", 4, 3, "needs exactly 4 teams")
    stage, _ = _stage(
        knockout_format, size=size, teams=teams, third=knockout_format != "single_round"
    )
    with pytest.raises(FixtureGenerationError, match=message):
        generate_fixtures(stage)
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

    generated = generate_fixtures(stage)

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
    assert generate_fixtures(full).notes() == ""
