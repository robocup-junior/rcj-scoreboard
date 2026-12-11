"""Swiss round generator; guards shared with RR/SE live in test_fixtures_dispatcher."""

from collections import Counter

import pytest
from django.db.models.deletion import RestrictedError

import soccer.results.standings
from core.models import StageEntry, StageRound
from core.tests.factories import StageRoundFactory
from soccer.fixtures import (
    FixtureGenerationError,
    generate_swiss_round,
    previous_round_status,
    swiss,
)
from soccer.fixtures.swiss import _played_pairs
from soccer.models import STAGE_TYPE_SWISS, Match
from soccer.tests.factories import MatchFactory, make_soccer_stage, report_match
from tests.audit_guard import unlogged_writes


def _swiss(n, rounds=3, **kwargs):
    return make_soccer_stage(STAGE_TYPE_SWISS, entries=n, swiss_rounds=rounds, **kwargs)


def _pair(match):
    return frozenset({match.home_team_id, match.away_team_id})


def _play(round_, *, cancel_first=False):
    """Complete every regular match of ``round_``: the lower team pk wins 2:1."""
    regular = list(round_.matches.filter(is_bye=False).order_by("sequence"))
    if cancel_first:
        cancelled = regular.pop(0)
        cancelled.status = Match.Status.CANCELLED
        cancelled.save()
    for m in regular:
        home_wins = m.home_team_id < m.away_team_id
        report_match(m, *((2, 1) if home_wins else (1, 2)))


def _play_rounds(stage, count):
    rounds = []
    for _ in range(count):
        rounds.append(generate_swiss_round(stage))
        _play(rounds[-1])
    return rounds


def _assert_nothing_written(stage, rounds, matches):
    assert StageRound.objects.filter(stage=stage).count() == rounds
    assert Match.objects.filter(stage=stage).count() == matches


@pytest.mark.django_db
class TestGuards:
    def test_refuses_fewer_than_two_active_entries(self):
        stage, _ = _swiss(1)
        with pytest.raises(FixtureGenerationError, match="at least 2"):
            generate_swiss_round(stage)

    def test_refuses_beyond_configured_rounds(self):
        stage, _ = _swiss(4, rounds=1)
        _play_rounds(stage, 1)
        with pytest.raises(FixtureGenerationError, match="configured maximum"):
            generate_swiss_round(stage)

    def test_refuses_while_previous_round_has_unplayed_matches(self):
        stage, _ = _swiss(4)
        generate_swiss_round(stage)
        with pytest.raises(FixtureGenerationError, match="unplayed match"):
            generate_swiss_round(stage)

    def test_refuses_empty_previous_round(self):
        """A match-less round row is corrupt state, not a completed round."""
        stage, _ = _swiss(4)
        StageRoundFactory(stage=stage, index=1)
        with pytest.raises(FixtureGenerationError, match="no matches"):
            generate_swiss_round(stage)

    def test_all_cancelled_previous_round_counts_as_complete(self):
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
        assert generate_swiss_round(stage).index == 2


@pytest.mark.django_db
class TestRoundOne:
    @pytest.mark.parametrize(("n", "regular", "byes"), [(4, 2, 0), (5, 2, 1), (6, 3, 0)])
    def test_every_active_team_plays_once(self, n, regular, byes):
        stage, entries = _swiss(n)
        round_ = generate_swiss_round(stage)
        matches = list(round_.matches.order_by("sequence"))
        assert round_.index == 1
        assert [m.sequence for m in matches] == list(range(1, regular + byes + 1))
        assert sum(m.is_bye for m in matches) == byes
        assert all(m.stage_id == stage.pk for m in matches)
        touched = [t for m in matches for t in (m.home_team_id, m.away_team_id) if t]
        assert sorted(touched) == sorted(e.team_id for e in entries)
        assert getattr(round_, swiss.GENERATED_MATCH_COUNT_ATTR) == regular + byes

    def test_bye_has_the_canonical_shape(self):
        stage, _ = _swiss(3)
        bye = generate_swiss_round(stage).matches.get(is_bye=True)
        points_win = stage.league.tournament.points_win
        assert bye.away_team_id is None
        assert bye.status == Match.Status.COMPLETED
        assert (bye.home_goals, bye.away_goals, bye.home_points, bye.away_points) == (
            10,
            0,
            points_win,
            0,
        )


@pytest.mark.django_db
class TestLaterRounds:
    @pytest.mark.parametrize(("n", "rounds"), [(2, 1), (5, 5), (6, 5)])
    def test_full_swiss_never_repeats_a_pair_or_a_bye(self, n, rounds):
        stage, _ = _swiss(n, rounds=rounds)
        _play_rounds(stage, rounds)
        regular = Match.objects.filter(stage=stage, is_bye=False)
        assert regular.count() == len({_pair(m) for m in regular}) == n // 2 * rounds
        byes = Counter(
            Match.objects.filter(stage=stage, is_bye=True).values_list("home_team_id", flat=True)
        )
        assert set(byes.values()) <= {1}

    def test_cancelled_match_does_not_count_as_played(self):
        stage, _ = _swiss(4)
        round_1 = generate_swiss_round(stage)
        cancelled = round_1.matches.order_by("sequence").first()
        _play(round_1, cancel_first=True)
        generate_swiss_round(stage)
        assert _pair(cancelled) not in _played_pairs(stage)

    def test_withdrawn_team_is_not_paired_and_parity_flips(self):
        stage, entries = _swiss(5)
        _play_rounds(stage, 1)
        with unlogged_writes("test data: a withdrawn team"):
            StageEntry.objects.filter(pk=entries[0].pk).update(status=StageEntry.Status.WITHDRAWN)
        round_2 = generate_swiss_round(stage)
        assert not round_2.matches.filter(is_bye=True).exists()
        teams = {t for m in round_2.matches.all() for t in (m.home_team_id, m.away_team_id)}
        assert entries[0].team_id not in teams
        assert len(teams) == 4


@pytest.mark.django_db
class TestFailuresRollBack:
    def test_no_rematch_free_pairing(self):
        # swiss_rounds=4 exceeds max_rounds_for(4); the factory bypasses clean().
        stage, _ = _swiss(4, rounds=4)
        _play_rounds(stage, 3)
        with pytest.raises(FixtureGenerationError, match="cannot be paired without rematches"):
            generate_swiss_round(stage)
        # Round 4 stays planned: three paired rounds (6 rows) plus its 2 pairing-pending rows.
        _assert_nothing_written(stage, rounds=4, matches=8)

    def test_every_team_already_had_a_bye(self):
        stage, _ = _swiss(3, rounds=4)
        _play_rounds(stage, 3)
        with pytest.raises(FixtureGenerationError, match="already received a bye"):
            generate_swiss_round(stage)
        _assert_nothing_written(stage, rounds=4, matches=7)

    def test_standings_losing_an_active_team(self, monkeypatch):
        stage, _ = _swiss(4)
        real_compute = soccer.results.standings.compute
        monkeypatch.setattr(
            soccer.results.standings, "compute", lambda s, **kw: real_compute(s, **kw)[:-1]
        )
        with pytest.raises(FixtureGenerationError, match="disagrees with standings"):
            generate_swiss_round(stage)
        _assert_nothing_written(stage, rounds=0, matches=0)

    def test_dfs_budget_exhaustion(self, monkeypatch):
        monkeypatch.setattr(swiss, "_DFS_PAIR_CALL_LIMIT", 0)
        stage, _ = _swiss(4)
        with pytest.raises(FixtureGenerationError, match="iteration budget"):
            generate_swiss_round(stage)
        _assert_nothing_written(stage, rounds=0, matches=0)


@pytest.mark.django_db
def test_stage_round_delete_is_restricted_but_stage_delete_cascades():
    stage, _ = _swiss(4)
    round_ = generate_swiss_round(stage)
    with pytest.raises(RestrictedError):
        round_.delete()
    stage.delete()
    assert not StageRound.objects.exists()
    assert not Match.objects.exists()


@pytest.mark.django_db
class TestPreviousRoundStatus:
    @pytest.mark.parametrize(("target", "previous_index"), [(1, None), (5, 4)])
    def test_none_without_a_previous_round_row(self, target, previous_index):
        stage, _ = _swiss(0)
        status = previous_round_status(stage, target_round_index=target)
        assert (status.state, status.previous_index) == ("none", previous_index)

    def test_empty_round_row(self):
        stage, _ = _swiss(0)
        StageRoundFactory(stage=stage, index=1)
        assert previous_round_status(stage, 2) == swiss.PreviousRoundStatus("empty", 1, 0)


@pytest.mark.django_db
def test_round_one_pairs_teams_by_entry_seed():
    stage, entries = _swiss(4)
    # Seeds 1..4 sit on entries 0..3; reverse them so the seed order differs from creation order.
    for entry, seed in zip(entries, [3, 4, 1, 2], strict=True):
        entry.seed = seed
        entry.save(update_fields=["seed"])
    round_ = generate_swiss_round(stage)
    pairs = {_pair(m) for m in round_.matches.all()}
    by_seed = [e.team_id for e in sorted(entries, key=lambda e: e.seed)]
    assert pairs == {frozenset(by_seed[:2]), frozenset(by_seed[2:])}


@pytest.mark.django_db
def test_round_one_without_seeds_follows_the_standings_fallback():
    stage, entries = _swiss(4)
    for entry in entries:
        entry.seed = None
        entry.save(update_fields=["seed"])
    round_ = generate_swiss_round(stage)
    assert len(round_.matches.all()) == 2
