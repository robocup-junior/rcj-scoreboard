"""Swiss round generator; guards shared with RR/SE live in test_fixtures_dispatcher."""

import random
from collections import Counter
from types import SimpleNamespace

import pytest
from django.db.models.deletion import RestrictedError

import soccer.results.standings
from core.models import StageEntry, StageRound
from core.tests.factories import StageRoundFactory
from soccer.fixtures import swiss
from soccer.fixtures.common import FixtureGenerationError
from soccer.fixtures.generate import generate_fixtures
from soccer.fixtures.swiss import played_pairs, previous_round_status
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.models.config import max_rounds_for
from soccer.tests.factories import MatchFactory, make_soccer_stage
from soccer.tests.swiss_fixtures_helpers import _play
from tests.audit_guard import unlogged_writes
from tests.facets import run_facets


def _swiss(n, rounds=3, **kwargs):
    return make_soccer_stage(STAGE_TYPE_SWISS, entries=n, swiss_rounds=rounds, **kwargs)


def _pair(match):
    return frozenset({match.home_team_id, match.away_team_id})


def _play_rounds(stage, count):
    rounds = []
    for _ in range(count):
        rounds.append(generate_fixtures(stage).round)
        _play(rounds[-1])
    return rounds


def _state(stage):
    return (
        StageRound.objects.filter(stage=stage).count(),
        Match.objects.filter(stage=stage).count(),
    )


@pytest.mark.parametrize(
    "size, rounds, leaves_after",
    [(n, max_rounds_for(n), None) for n in range(4, 12)] + [(6, 4, 2)],
)
def test_no_planned_round_dead_ends_whatever_the_results(size, rounds, leaves_after):
    """Ten stages with random results; in the last case one of six teams leaves after round 2,
    and only the right byes keep the two rounds after it playable."""
    rng = random.Random(size)
    for _ in range(10):
        points, played, byes = dict.fromkeys(range(size), 0), set(), set()
        for index in range(rounds):
            if index == leaves_after:
                del points[rng.randrange(size)]
            ranked = [
                SimpleNamespace(pk=pk) for pk in sorted(points, key=lambda pk: (-points[pk], pk))
            ]
            paired = swiss.pair_teams(
                ranked, played, prior_bye_team_ids=byes, rounds_left=rounds - index - 1
            )
            assert paired is not None, f"round {index + 1} cannot be paired"
            bye, pairs = paired
            ids = {frozenset((home.pk, away.pk)) for home, away in pairs}
            assert len(ids) == len(points) // 2 and not ids & played
            played |= ids
            if bye is not None:
                assert bye.pk not in byes
                byes.add(bye.pk)
                points[bye.pk] += 3
            for home, away in pairs:
                points[rng.choice((home, away)).pk] += 3


def facet_the_guards_refuse_what_cannot_be_paired():
    stage, _ = _swiss(1)
    with pytest.raises(FixtureGenerationError, match="at least 2"):
        generate_fixtures(stage)

    stage, _ = _swiss(4, rounds=1)
    _play_rounds(stage, 1)
    with pytest.raises(FixtureGenerationError, match="configured maximum"):
        generate_fixtures(stage)

    # A match-less round row is corrupt state, not a completed round.
    stage, _ = _swiss(4)
    StageRoundFactory(stage=stage, index=1)
    with pytest.raises(FixtureGenerationError, match="no matches"):
        generate_fixtures(stage)

    # An all-cancelled previous round counts as complete.
    stage, entries = _swiss(4)
    round_1 = StageRoundFactory(stage=stage, index=1)
    for home, away in ((0, 1), (2, 3)):
        MatchFactory(
            stage=stage,
            stage_round=round_1,
            home_team=entries[home].team,
            away_team=entries[away].team,
            status=Match.Status.CANCELLED,
        )
    assert generate_fixtures(stage).round.index == 2

    # The status of the previous round row.
    stage, _ = _swiss(0)
    for target, previous_index in [(1, None), (5, 4)]:
        status = previous_round_status(stage, target_round_index=target)
        assert (status.state, status.previous_index) == ("none", previous_index)
    StageRoundFactory(stage=stage, index=1)
    assert previous_round_status(stage, 2) == swiss.PreviousRoundStatus("empty", 1, 0)


def facet_a_four_team_swiss_pairs_by_seed_keeps_failures_rolled_back_and_runs_out_of_pairings():
    # swiss_rounds=4 exceeds max_rounds_for(4); the factory bypasses clean().
    stage, entries = _swiss(4, rounds=4)
    # Seeds 1..4 sit on entries 0..3; reverse them so the seed order differs from creation order.
    for entry, seed in zip(entries, [3, 4, 1, 2], strict=True):
        entry.seed = seed
        entry.save(update_fields=["seed"])
    round_1 = generate_fixtures(stage).round
    pairs = {_pair(m) for m in round_1.matches.all()}
    by_seed = [e.team_id for e in sorted(entries, key=lambda e: e.seed)]
    assert pairs == {frozenset(by_seed[:2]), frozenset(by_seed[2:])}
    before = _state(stage)
    with pytest.raises(FixtureGenerationError, match="unplayed match"):
        generate_fixtures(stage)
    assert _state(stage) == before

    # A cancelled match does not count as played.
    cancelled = round_1.matches.order_by("sequence").first()
    _play(round_1, cancel_first=True)
    generate_fixtures(stage)
    assert _pair(cancelled) not in played_pairs(stage)
    _play(StageRound.objects.get(stage=stage, index=2))

    # A standings list that loses an active team, and an exhausted search budget, roll back.
    before = _state(stage)
    real_compute = soccer.results.standings.compute
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(soccer.results.standings, "compute", lambda s: real_compute(s)[:-1])
        with pytest.raises(FixtureGenerationError, match="disagrees with standings"):
            generate_fixtures(stage)
    assert _state(stage) == before
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(swiss, "_DFS_PAIR_CALL_LIMIT", 0)
        with pytest.raises(FixtureGenerationError, match="iteration budget"):
            generate_fixtures(stage)
    assert _state(stage) == before

    generate_fixtures(stage)
    _play(StageRound.objects.get(stage=stage, index=3))
    before = _state(stage)
    with pytest.raises(FixtureGenerationError, match="cannot be paired without rematches"):
        generate_fixtures(stage)
    # Round 4 stays planned: nothing was written by the failed pairing.
    assert _state(stage) == before

    # A round cannot be deleted by itself, but its stage takes everything with it.
    with pytest.raises(RestrictedError):
        round_1.delete()
    stage.delete()
    assert not StageRound.objects.exists()
    assert not Match.objects.exists()


def facet_round_one_of_five_gives_one_bye_and_a_full_swiss_never_repeats_a_pair_or_a_bye():
    stage, entries = _swiss(5, rounds=5)
    written = generate_fixtures(stage)
    round_ = written.round
    matches = list(round_.matches.order_by("sequence"))
    assert round_.index == 1
    assert [m.sequence for m in matches] == [1, 2, 3]
    assert sum(m.is_bye for m in matches) == 1
    assert all(m.stage_id == stage.pk for m in matches)
    touched = [t for m in matches for t in (m.home_team_id, m.away_team_id) if t]
    assert sorted(touched) == sorted(e.team_id for e in entries)
    assert len(written) == 3
    # The bye has the canonical shape.
    bye = round_.matches.get(is_bye=True)
    points_win = stage.league.tournament.points_win
    assert bye.away_team_id is None
    assert bye.status == Match.Status.COMPLETED
    assert (bye.home_goals, bye.away_goals, bye.home_points, bye.away_points) == (
        10,
        0,
        points_win,
        0,
    )
    _play(round_)
    _play_rounds(stage, 4)
    regular = Match.objects.filter(stage=stage, is_bye=False)
    assert regular.count() == len({_pair(m) for m in regular}) == 2 * 5
    byes = Counter(
        Match.objects.filter(stage=stage, is_bye=True).values_list("home_team_id", flat=True)
    )
    assert set(byes.values()) == {1} and len(byes) == 5


def facet_a_withdrawn_team_is_not_paired_and_parity_flips():
    stage, entries = _swiss(5)
    _play_rounds(stage, 1)
    with unlogged_writes("test data: a withdrawn team"):
        StageEntry.objects.filter(pk=entries[0].pk).update(status=StageEntry.Status.WITHDRAWN)
    round_2 = generate_fixtures(stage).round
    assert not round_2.matches.filter(is_bye=True).exists()
    teams = {t for m in round_2.matches.all() for t in (m.home_team_id, m.away_team_id)}
    assert entries[0].team_id not in teams
    assert len(teams) == 4


def facet_every_team_already_had_a_bye():
    stage, _ = _swiss(3, rounds=4)
    _play_rounds(stage, 3)
    before = _state(stage)
    with pytest.raises(FixtureGenerationError, match="already received a bye"):
        generate_fixtures(stage)
    assert _state(stage) == before


@pytest.mark.sweep
@pytest.mark.django_db
def test_the_swiss_generator_part_1():
    """The Swiss generator: one stage per facet, each rolled back (run_facets), so the per-test cost is paid once. (Part 1 of 2.)"""
    run_facets(
        locals(),
        facet_round_one_of_five_gives_one_bye_and_a_full_swiss_never_repeats_a_pair_or_a_bye,
        facet_a_withdrawn_team_is_not_paired_and_parity_flips,
        facet_every_team_already_had_a_bye,
    )


@pytest.mark.django_db
def test_the_swiss_generator_part_2():
    """The Swiss generator: one stage per facet, each rolled back (run_facets), so the per-test cost is paid once. (Part 2 of 2.)"""
    run_facets(
        locals(),
        facet_the_guards_refuse_what_cannot_be_paired,
        facet_a_four_team_swiss_pairs_by_seed_keeps_failures_rolled_back_and_runs_out_of_pairings,
    )
