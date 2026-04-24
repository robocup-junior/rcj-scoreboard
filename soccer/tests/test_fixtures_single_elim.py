"""Tests for the Single Elim fixture generator (#23)."""

from unittest import mock

import pytest

from core.tests.factories import StageEntryFactory, StageFactory
from soccer.fixtures import FixtureGenerationError, generate_single_elim
from soccer.fixtures.single_elim import MatchSpec, _bracket_plan, _round_labels
from soccer.models import STAGE_TYPE_ROUND_ROBIN, STAGE_TYPE_SINGLE_ELIM, Match
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory


@pytest.mark.django_db
class TestSingleElimGuards:
    def test_refuses_non_se_stage(self):
        stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
        SoccerStageConfigFactory(stage=stage)
        with pytest.raises(FixtureGenerationError, match="not a single-elim"):
            generate_single_elim(stage)

    def test_refuses_missing_config(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        # No SoccerStageConfigFactory call — config missing.
        with pytest.raises(FixtureGenerationError, match="no SoccerStageConfig"):
            generate_single_elim(stage)

    def test_refuses_se_bracket_size_unset(self):
        """Raw .update() forces se_bracket_size=None on an SE config row
        (setting rr_legs=2 keeps the exactly_one_type_field CheckConstraint
        happy). Only SoccerStageConfig.clean() normally rejects this;
        the fixture guard is the last line of defence."""
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        config = SoccerStageConfigFactory(stage=stage)
        type(config).objects.filter(pk=config.pk).update(se_bracket_size=None, rr_legs=2)
        stage = type(stage).objects.get(pk=stage.pk)
        with pytest.raises(FixtureGenerationError, match="no se_bracket_size"):
            generate_single_elim(stage)

    def test_refuses_existing_matches(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        StageEntryFactory(stage=stage, seed=1)
        StageEntryFactory(stage=stage, seed=2)
        MatchFactory(stage=stage, sequence=99)
        with pytest.raises(FixtureGenerationError, match="already has"):
            generate_single_elim(stage)

    def test_refuses_zero_teams(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        with pytest.raises(FixtureGenerationError, match="no active StageEntry"):
            generate_single_elim(stage)

    def test_refuses_one_team(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        StageEntryFactory(stage=stage, seed=1)
        with pytest.raises(FixtureGenerationError, match="at least 2 teams"):
            generate_single_elim(stage)

    def test_refuses_teams_exceeding_bracket(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for i in range(5):
            StageEntryFactory(stage=stage, seed=i + 1)
        with pytest.raises(FixtureGenerationError, match=r"5 teams.*bracket.*4"):
            generate_single_elim(stage)

    def test_refuses_unsupported_se_bracket_size(self):
        """Regression: `_bracket_plan` raises ValueError for bracket_size
        not in SUPPORTED_SE_BRACKET_SIZES, which would surface as a 500 on
        POST because the view only catches FixtureGenerationError. The guard
        must reject the row BEFORE the planner runs.

        DB CHECK constraint prevents writing se_bracket_size=3 via the ORM,
        so we monkeypatch the soccer_config property.
        """
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for _ in range(3):
            StageEntryFactory(stage=stage)

        config = stage.soccer_config
        fake_config = mock.MagicMock(spec=config, se_bracket_size=3)
        with (
            mock.patch.object(
                type(stage),
                "soccer_config",
                new_callable=mock.PropertyMock,
                return_value=fake_config,
            ),
            pytest.raises(FixtureGenerationError, match="not in"),
        ):
            generate_single_elim(stage)


class TestRoundLabels:
    """Pure helper — maps round-entering team count → per-match labels.

    The suffix after the colon in ``R{N}:{i}`` matches the textbook
    abbreviation for named rounds: ``F`` (size 2), ``SF{1..2}`` (size 4),
    ``QF{1..4}`` (size 8), ``R{N}:{i}`` for sizes 16+.
    """

    def test_size_2_returns_final(self):
        assert _round_labels(round_size=2) == ["F"]

    def test_size_4_returns_two_semis(self):
        assert _round_labels(round_size=4) == ["SF1", "SF2"]

    def test_size_8_returns_four_quarters(self):
        assert _round_labels(round_size=8) == ["QF1", "QF2", "QF3", "QF4"]

    def test_size_16_uses_sized_labels(self):
        assert _round_labels(round_size=16) == [f"R16:{i}" for i in range(1, 9)]

    def test_size_32_uses_sized_labels(self):
        assert _round_labels(round_size=32) == [f"R32:{i}" for i in range(1, 17)]


class TestBracketPlanFull:
    """Full brackets (T == B). Covers B=2, B=4, B=8, B=16; bronze on/off.

    ``_bracket_plan`` is pure: inputs are ints ``t``, ``bracket_size``,
    ``has_bronze``; output is an ordered list of MatchSpec tuples.
    Seeds use 1-based indices; None means "virtual" (covered in
    TestBracketPlanVirtual).
    """

    def test_b2_no_bronze(self):
        plan = _bracket_plan(t=2, bracket_size=2, has_bronze=False)
        assert plan == [
            MatchSpec(
                sequence=1,
                label="F",
                home_seed=1,
                away_seed=2,
                home_placeholder="",
                away_placeholder="",
            ),
        ]

    def test_b2_bronze_flag_ignored(self):
        # B=2 has no semis, so bronze is silently skipped.
        plan = _bracket_plan(t=2, bracket_size=2, has_bronze=True)
        assert [m.label for m in plan] == ["F"]

    def test_b4_no_bronze(self):
        plan = _bracket_plan(t=4, bracket_size=4, has_bronze=False)
        assert [m.label for m in plan] == ["SF1", "SF2", "F"]
        # SF1: seed 1 vs seed 4 (upper seed home)
        assert plan[0].home_seed == 1 and plan[0].away_seed == 4
        # SF2: seed 2 vs seed 3
        assert plan[1].home_seed == 2 and plan[1].away_seed == 3
        # Final: placeholders, no teams
        assert plan[2].home_seed is None and plan[2].away_seed is None
        assert plan[2].home_placeholder.endswith("SF1")
        assert plan[2].away_placeholder.endswith("SF2")
        assert plan[2].home_placeholder.startswith("Winner of ")

    def test_b4_with_bronze(self):
        plan = _bracket_plan(t=4, bracket_size=4, has_bronze=True)
        assert [m.label for m in plan] == ["SF1", "SF2", "F", "3RD"]
        bronze = plan[-1]
        assert bronze.home_seed is None and bronze.away_seed is None
        assert bronze.home_placeholder.startswith("Runner-up of ")
        assert bronze.home_placeholder.endswith("SF1")
        assert bronze.away_placeholder.endswith("SF2")

    def test_b8_with_bronze(self):
        plan = _bracket_plan(t=8, bracket_size=8, has_bronze=True)
        assert [m.label for m in plan] == [
            "QF1",
            "QF2",
            "QF3",
            "QF4",
            "SF1",
            "SF2",
            "F",
            "3RD",
        ]
        # Standard seeded bracket (recursive expansion): pairs in walk
        # order are (1,8), (4,5), (2,7), (3,6). Upper half (QF1, QF2)
        # feeds SF1; lower half (QF3, QF4) feeds SF2. This is
        # functionally equivalent to other visual bracket conventions
        # (same tournament outcome); the pair-order choice is
        # cosmetic and pinned by the algorithm in §3 of the design
        # doc.
        assert (plan[0].home_seed, plan[0].away_seed) == (1, 8)
        assert (plan[1].home_seed, plan[1].away_seed) == (4, 5)
        assert (plan[2].home_seed, plan[2].away_seed) == (2, 7)
        assert (plan[3].home_seed, plan[3].away_seed) == (3, 6)
        # SF1 fed by QF1 and QF2; SF2 fed by QF3 and QF4.
        assert plan[4].home_placeholder.endswith("QF1")
        assert plan[4].away_placeholder.endswith("QF2")
        assert plan[5].home_placeholder.endswith("QF3")
        assert plan[5].away_placeholder.endswith("QF4")

    def test_b8_pair_seeds_form_complete_bracket(self):
        """Property check: every seed 1..B appears exactly once in R1
        pairs, and each pair sums to B+1 (mirror seeding)."""
        plan = _bracket_plan(t=8, bracket_size=8, has_bronze=False)
        r1_pairs = [(m.home_seed, m.away_seed) for m in plan if m.label.startswith("QF")]
        seeds = sorted([s for pair in r1_pairs for s in pair])
        assert seeds == list(range(1, 9))
        for home, away in r1_pairs:
            assert home + away == 9

    def test_b16_no_bronze(self):
        plan = _bracket_plan(t=16, bracket_size=16, has_bronze=False)
        labels = [m.label for m in plan]
        assert labels[:8] == [f"R16:{i}" for i in range(1, 9)]
        assert labels[8:12] == ["QF1", "QF2", "QF3", "QF4"]
        assert labels[12:14] == ["SF1", "SF2"]
        assert labels[14] == "F"
        assert len(labels) == 15

    def test_b16_seeding_is_standard(self):
        plan = _bracket_plan(t=16, bracket_size=16, has_bronze=False)
        # Recursive-expansion bracket for B=16:
        # upper half feeds SF1 via QF1/QF2; lower feeds SF2 via QF3/QF4.
        # Concrete R1 walk below.
        r16_pairs = [(m.home_seed, m.away_seed) for m in plan[:8]]
        assert r16_pairs == [
            (1, 16),
            (8, 9),
            (4, 13),
            (5, 12),
            (2, 15),
            (7, 10),
            (3, 14),
            (6, 11),
        ]

    def test_b16_r1_is_complete_mirror_seeding(self):
        """Property check for B=16: every seed 1..16 appears once in
        R1, and each pair sums to 17."""
        plan = _bracket_plan(t=16, bracket_size=16, has_bronze=False)
        r1_pairs = [(m.home_seed, m.away_seed) for m in plan[:8]]
        seeds = sorted([s for pair in r1_pairs for s in pair])
        assert seeds == list(range(1, 17))
        for home, away in r1_pairs:
            assert home + away == 17


class TestBracketPlanVirtual:
    """T < B. Virtual seats propagate real teams into the next round;
    some rounds produce fewer than ``B/2``, ``B/4``, ... matches."""

    def test_b4_t3_one_bye_one_real_sf(self):
        plan = _bracket_plan(t=3, bracket_size=4, has_bronze=True)
        # Bracket-position SF1 (pair seeds 1 vs 4v) is skipped; bracket-
        # position SF2 (seeds 2 vs 3) is real and renumbered to label
        # "SF1". Final pre-fills seed 1 on home; away waits for SF1.
        assert [m.label for m in plan] == ["SF1", "F"]
        sf1 = plan[0]
        assert (sf1.home_seed, sf1.away_seed) == (2, 3)
        final = plan[1]
        assert final.home_seed == 1
        assert final.away_seed is None
        assert final.away_placeholder.endswith("SF1")
        # Bronze skipped — only one SF is a real match row.
        assert not any(m.label == "3RD" for m in plan)

    def test_b4_t2_both_sfs_skipped(self):
        plan = _bracket_plan(t=2, bracket_size=4, has_bronze=True)
        # Seeds 3, 4 virtual; both SF pairings collapse to byes.
        # Final = seed 1 vs seed 2 directly. No bronze.
        assert [m.label for m in plan] == ["F"]
        final = plan[0]
        assert (final.home_seed, final.away_seed) == (1, 2)

    def test_b8_t6_worked_example(self):
        plan = _bracket_plan(t=6, bracket_size=8, has_bronze=True, code_prefix="LW#2:")
        # Seat walk: [1, 8v, 4, 5, 2, 7v, 3, 6].
        # R1 slots: (1,8v)→bye, (4,5)→QF1, (2,7v)→bye, (3,6)→QF2.
        labels = [m.label for m in plan]
        assert labels == ["QF1", "QF2", "SF1", "SF2", "F", "3RD"]
        qf1, qf2 = plan[0], plan[1]
        assert (qf1.home_seed, qf1.away_seed) == (4, 5)
        assert (qf2.home_seed, qf2.away_seed) == (3, 6)
        sf1, sf2 = plan[2], plan[3]
        # SF1 home = seed 1 (bye-propagated); away = Winner of QF1.
        assert sf1.home_seed == 1 and sf1.away_seed is None
        assert sf1.away_placeholder == "Winner of LW#2:QF1"
        # SF2 home = seed 2 (bye-propagated); away = Winner of QF2.
        assert sf2.home_seed == 2 and sf2.away_seed is None
        assert sf2.away_placeholder == "Winner of LW#2:QF2"
        bronze = plan[-1]
        assert bronze.label == "3RD"
        assert bronze.home_placeholder == "Runner-up of LW#2:SF1"
        assert bronze.away_placeholder == "Runner-up of LW#2:SF2"

    def test_b8_t5_three_byes_bronze_present(self):
        plan = _bracket_plan(t=5, bracket_size=8, has_bronze=True)
        # Seats: [1, 8v, 4, 5, 2, 7v, 3, 6v]. Real R1: only (4,5).
        # SF1: seed 1 vs Winner of QF1. SF2: seed 2 vs seed 3 (both bye).
        labels = [m.label for m in plan]
        assert labels == ["QF1", "SF1", "SF2", "F", "3RD"]
        # Both SFs are real match rows (SF2 has both sides pre-filled
        # from byes but is still a row); bronze is emitted.

    def test_b16_t10_propagates_into_qfs(self):
        plan = _bracket_plan(t=10, bracket_size=16, has_bronze=False)
        labels = [m.label for m in plan]
        # Seat walk for B=16 (see TestBracketPlanFull); seeds 11..16
        # are virtual. Two R1 pairs are both-real: (8, 9) and (7, 10).
        r16_count = sum(1 for m in plan if m.label.startswith("R16:"))
        assert r16_count == 2
        # All four QFs still emit as rows (some with pre-filled teams
        # from bye-propagation); two SFs; one final.
        qf_count = sum(1 for m in plan if m.label.startswith("QF"))
        assert qf_count == 4
        assert labels.count("SF1") == 1 and labels.count("SF2") == 1
        assert labels.count("F") == 1


@pytest.mark.django_db
class TestSingleElimEndToEnd:
    """DB-backed: generate_single_elim persists Match rows with the
    right codes, placeholders, sequence numbering, and home/away
    orientation."""

    def _se_stage(self, *, bracket_size, team_count, has_third_place=True):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        stage.league.tournament.has_third_place_match = has_third_place
        stage.league.tournament.save(update_fields=["has_third_place_match"])
        SoccerStageConfigFactory(stage=stage, se_bracket_size=bracket_size)
        entries = [StageEntryFactory(stage=stage, seed=i + 1) for i in range(team_count)]
        return stage, entries

    def test_b4_t4_with_bronze_persists_correctly(self):
        stage, entries = self._se_stage(bracket_size=4, team_count=4)
        matches = generate_single_elim(stage)

        assert [m.sequence for m in matches] == [1, 2, 3, 4]
        abbrev = stage.league.abbrev
        order = stage.order
        codes = [m.code for m in matches]
        assert codes == [
            f"{abbrev}#{order}:SF1",
            f"{abbrev}#{order}:SF2",
            f"{abbrev}#{order}:F",
            f"{abbrev}#{order}:3RD",
        ]

        sf1, sf2, final, bronze = matches
        # Upper seed is home.
        assert sf1.home_team == entries[0].team and sf1.away_team == entries[3].team
        assert sf2.home_team == entries[1].team and sf2.away_team == entries[2].team
        # Final and bronze have placeholders only.
        assert final.home_team is None and final.away_team is None
        assert final.home_placeholder == f"Winner of {abbrev}#{order}:SF1"
        assert final.away_placeholder == f"Winner of {abbrev}#{order}:SF2"
        assert bronze.home_placeholder == f"Runner-up of {abbrev}#{order}:SF1"
        assert bronze.away_placeholder == f"Runner-up of {abbrev}#{order}:SF2"
        # None of the rows are ``is_bye`` (spec §7.3: SE has no bye rows).
        assert all(not m.is_bye for m in matches)
        # All rows scheduled.
        assert all(m.status == Match.Status.SCHEDULED for m in matches)

    def test_b8_t6_worked_example_persists(self):
        stage, entries = self._se_stage(bracket_size=8, team_count=6)
        matches = generate_single_elim(stage)
        by_code = {m.code: m for m in matches}
        abbrev = stage.league.abbrev
        order = stage.order

        # Two real QFs (renumbered QF1, QF2); no QF3/QF4 rows.
        assert f"{abbrev}#{order}:QF1" in by_code
        assert f"{abbrev}#{order}:QF2" in by_code
        assert f"{abbrev}#{order}:QF3" not in by_code
        assert f"{abbrev}#{order}:QF4" not in by_code

        qf1 = by_code[f"{abbrev}#{order}:QF1"]
        assert qf1.home_team == entries[3].team  # seed 4
        assert qf1.away_team == entries[4].team  # seed 5

        sf1 = by_code[f"{abbrev}#{order}:SF1"]
        assert sf1.home_team == entries[0].team  # seed 1 (bye-propagated)
        assert sf1.away_team is None
        assert sf1.away_placeholder == f"Winner of {abbrev}#{order}:QF1"

    def test_no_bronze_when_disabled(self):
        stage, _ = self._se_stage(bracket_size=4, team_count=4, has_third_place=False)
        matches = generate_single_elim(stage)
        assert not any(m.code.endswith(":3RD") for m in matches)

    def test_b8_t5_bronze_present_with_feeders(self):
        stage, _ = self._se_stage(bracket_size=8, team_count=5)
        matches = generate_single_elim(stage)
        bronze = [m for m in matches if m.code.endswith(":3RD")]
        assert len(bronze) == 1

    def test_b2_t2_single_final(self):
        stage, entries = self._se_stage(bracket_size=2, team_count=2)
        matches = generate_single_elim(stage)
        assert len(matches) == 1
        final = matches[0]
        assert final.code.endswith(":F")
        assert final.home_team == entries[0].team
        assert final.away_team == entries[1].team


@pytest.mark.django_db
class TestSingleElimAuditAndFreeze:
    def test_actor_stamps_auditlog(self):
        from auditlog.models import LogEntry
        from django.contrib.auth import get_user_model
        from django.contrib.contenttypes.models import ContentType

        user = get_user_model().objects.create_user(
            username="host", email="host@example.com", password="irrelevant"
        )
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        for i in range(4):
            StageEntryFactory(stage=stage, seed=i + 1)

        matches = generate_single_elim(stage, actor=user)
        ct = ContentType.objects.get_for_model(Match)
        for match in matches:
            logs = LogEntry.objects.filter(
                content_type=ct,
                object_pk=str(match.pk),
                action=LogEntry.Action.CREATE,
            )
            assert logs.exists()
            assert all(log.actor_id == user.id for log in logs)

    def test_freezes_active_entries(self):
        stage = StageFactory(stage_type=STAGE_TYPE_SINGLE_ELIM)
        SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
        entries = [StageEntryFactory(stage=stage, seed=i + 1) for i in range(4)]
        for e in entries:
            assert e.frozen_at is None

        generate_single_elim(stage)

        for e in entries:
            e.refresh_from_db()
            assert e.frozen_at is not None


class TestBracketPlanInvariants:
    """Property-style sweep across every supported (T, B) combo.

    The per-size tests above pin specific outputs; this class checks
    structural invariants that must hold regardless of the exact
    pair-ordering convention. Catches regressions if the algorithm is
    refactored (e.g. label compaction, slot representation).
    """

    # Covers the full product whitelist (SoccerStageConfig allows up to
    # 256). Upper sizes are fast in pure Python since ``_bracket_plan``
    # is linear in bracket size.
    SUPPORTED_SIZES = [2, 4, 8, 16, 32, 64, 128, 256]

    def _all_t_b(self):
        for b in self.SUPPORTED_SIZES:
            for t in range(2, b + 1):
                yield t, b

    def test_every_seed_appears_exactly_once_across_all_combos(self):
        """Every real team must appear in exactly one match row (no
        duplicates, none missing). Using ``Counter`` rather than
        ``set`` so a regression that writes the same seed into two
        different MatchSpecs is caught."""
        from collections import Counter

        for t, b in self._all_t_b():
            for has_bronze in (False, True):
                plan = _bracket_plan(t=t, bracket_size=b, has_bronze=has_bronze)
                counts: Counter[int] = Counter()
                for spec in plan:
                    if spec.home_seed is not None:
                        counts[spec.home_seed] += 1
                    if spec.away_seed is not None:
                        counts[spec.away_seed] += 1
                expected = {seed: 1 for seed in range(1, t + 1)}
                assert dict(counts) == expected, (
                    f"B={b} T={t} bronze={has_bronze}: seed counts {dict(counts)} != {expected}"
                )

    def test_labels_are_unique_across_all_combos(self):
        for t, b in self._all_t_b():
            for has_bronze in (False, True):
                plan = _bracket_plan(t=t, bracket_size=b, has_bronze=has_bronze)
                labels = [spec.label for spec in plan]
                assert len(labels) == len(set(labels)), (
                    f"B={b} T={t} bronze={has_bronze}: duplicate labels in {labels}"
                )

    def test_sequences_are_contiguous_from_1(self):
        for t, b in self._all_t_b():
            plan = _bracket_plan(t=t, bracket_size=b, has_bronze=True)
            sequences = [spec.sequence for spec in plan]
            assert sequences == list(range(1, len(plan) + 1)), (
                f"B={b} T={t}: sequences not contiguous: {sequences}"
            )

    def test_placeholders_reference_only_earlier_emitted_codes(self):
        """Every ``"Winner of {code}"`` and ``"Runner-up of {code}"``
        must reference a label that was emitted EARLIER in the plan
        (topological order). This is the contract the #24 resolver
        will rely on — a feeder cannot forward-reference. We build
        ``seen_codes`` incrementally while iterating rather than
        from the whole plan, so a bug that emits the final before
        its semis is caught."""
        for t, b in self._all_t_b():
            for has_bronze in (False, True):
                plan = _bracket_plan(
                    t=t,
                    bracket_size=b,
                    has_bronze=has_bronze,
                    code_prefix="X:",
                )
                seen_codes: set[str] = set()
                for spec in plan:
                    for ph in (spec.home_placeholder, spec.away_placeholder):
                        if not ph:
                            continue
                        if ph.startswith("Winner of "):
                            target = ph.removeprefix("Winner of ")
                        elif ph.startswith("Runner-up of "):
                            target = ph.removeprefix("Runner-up of ")
                        else:
                            raise AssertionError(
                                f"B={b} T={t}: unexpected placeholder "
                                f"form {ph!r} in label {spec.label}"
                            )
                        assert target in seen_codes, (
                            f"B={b} T={t} bronze={has_bronze}: label "
                            f"{spec.label} references {target!r} which "
                            f"has not been emitted yet. "
                            f"seen={sorted(seen_codes)}"
                        )
                    seen_codes.add(f"X:{spec.label}")

    def test_bronze_present_iff_two_sfs_emitted(self):
        for t, b in self._all_t_b():
            plan = _bracket_plan(t=t, bracket_size=b, has_bronze=True)
            sf_count = sum(1 for s in plan if s.label in ("SF1", "SF2"))
            bronze_count = sum(1 for s in plan if s.label == "3RD")
            if sf_count == 2:
                assert bronze_count == 1, f"B={b} T={t}: 2 SFs emitted but no bronze row"
            else:
                assert bronze_count == 0, (
                    f"B={b} T={t}: {sf_count} SFs emitted but bronze was still generated"
                )

    def test_r1_pairs_sum_to_b_plus_1_for_full_brackets(self):
        """Mirror seeding invariant: pair (i, B+1-i). Only holds when
        T == B (no byes)."""
        for b in self.SUPPORTED_SIZES:
            plan = _bracket_plan(t=b, bracket_size=b, has_bronze=False)
            r1 = [s for s in plan if s.home_seed is not None and s.away_seed is not None]
            if b == 2:
                continue  # one match, trivially (1+2=3)
            # R1 rows are the ones where both sides are concrete
            # teams AND the label is the first-round label.
            first_round_label_prefix = "SF" if b == 4 else "QF" if b == 8 else f"R{b}:"
            first_round = [s for s in r1 if s.label.startswith(first_round_label_prefix)]
            for spec in first_round:
                assert spec.home_seed + spec.away_seed == b + 1, (
                    f"B={b}: pair ({spec.home_seed}, {spec.away_seed}) does not sum to {b + 1}"
                )


class TestBracketPlanInputValidation:
    """``_bracket_plan`` fails closed on malformed inputs — protects
    future preview / auto-seed callers from hitting infinite recursion
    in ``_bracket_seed_order`` when a buggy code path passes an
    unsupported bracket size or out-of-range team count."""

    @pytest.mark.parametrize("bad_size", [0, 1, 3, 5, 6, 7, 9, 512, 1024])
    def test_rejects_unsupported_bracket_size(self, bad_size):
        # Rejects both non-power-of-two values AND mathematically-valid
        # powers of two outside the product-supported whitelist so
        # callers don't allocate huge seat lists on a typo.
        with pytest.raises(ValueError, match="bracket_size must be one of"):
            _bracket_plan(t=2, bracket_size=bad_size, has_bronze=False)

    @pytest.mark.parametrize("bad_t", [0, 1, 5])
    def test_rejects_out_of_range_t(self, bad_t):
        with pytest.raises(ValueError, match=r"2 <= t <= bracket_size"):
            _bracket_plan(t=bad_t, bracket_size=4, has_bronze=False)
