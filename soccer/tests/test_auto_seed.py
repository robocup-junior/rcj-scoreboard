"""soccer.services.auto_seed: seed an SE stage from its source stage's standings."""

import threading

import pytest
from django.db import connection, connections

from core.models import Stage, StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    UserFactory,
)
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    SoccerStageConfig,
)
from soccer.services import AutoSeedError, AutoSeedTieAtCut, ConfirmedCutSnapshot
from soccer.services.auto_seed import _detect_cut_tie, auto_seed_from_source
from soccer.standings import Row
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match


def _rows(*specs):
    """``("B", 6, 2, True)`` -> a Row for team "B" on 6 points, GD 2, fallback-resolved."""
    rows = []
    for name, points, goal_diff, *resolved in specs:
        row = Row(team=name, points=points, goal_diff=goal_diff)
        row.resolved_by_fallback = bool(resolved and resolved[0])
        rows.append(row)
    return rows


@pytest.mark.parametrize(
    ("rows", "n", "tied"),
    [
        (_rows(("A", 9, 3), ("B", 6, 2), ("C", 3, -1), ("D", 0, -4)), 2, ""),
        (_rows(("A", 9, 3), ("B", 6, 2), ("C", 6, 2, True), ("D", 0, -4)), 2, "BC"),
        (_rows(("A", 9, 3), ("B", 6, 2), ("C", 6, 2), ("D", 0, -4)), 2, ""),  # H2H decided it
        (_rows(("A", 9, 3), ("B", 6, 2), ("C", 3, -1), ("D", 3, -1, True)), 2, ""),  # below cut
        (_rows(("A", 6, 2), ("B", 6, 2, True)), 2, ""),  # everyone qualifies
        (
            _rows(("A", 9, 3), ("B", 4, 0), ("C", 4, 0, True), ("D", 4, 0, True), ("E", 0, -3)),
            3,
            "BCD",
        ),
        (
            _rows(
                ("A", 99, 99), ("B", 50, 0), ("C", 50, 0, True), ("D", 50, 0, True), ("E", 1, -1)
            ),
            4,
            "",
        ),
    ],
)
def test_detect_cut_tie(rows, n, tied):
    assert "".join(_detect_cut_tie(rows, n=n)) == tied


def _link(target, source):
    SoccerStageConfig.objects.filter(stage=target).update(seed_source_stage=source)


def _target(source, size=4, *, league=None, order=None):
    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=league or source.league,
        order=source.order + 1 if order is None else order,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=size)
    _link(target, source)
    return target


def _source(n_teams, *, cycle=False):
    """RR source where team i beats team j (i < j) 1:0; ``cycle`` makes A>B>C>A instead."""
    league = LeagueFactory()
    source = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN, league=league, order=1)
    SoccerStageConfigFactory(stage=source, rr_legs=1)
    names = "ABC" if cycle else [f"T{i}" for i in range(1, n_teams + 1)]
    teams = [TeamFactory(league=league, name=name, start_number=i) for i, name in enumerate(names)]
    for team in teams:
        StageEntryFactory(stage=source, team=team)
    if cycle:
        pairs = [(teams[0], teams[1]), (teams[1], teams[2]), (teams[2], teams[0])]
    else:
        pairs = [(home, away) for i, home in enumerate(teams) for away in teams[i + 1 :]]
    reporter = UserFactory()
    for home, away in pairs:
        match = MatchFactory(stage=source, home_team=home, away_team=away)
        report_match(match, 1, 0, reporter=reporter)
    return source, teams


def _seeded(result):
    return [(entry.team.name, entry.seed) for entry in result.entries]


@pytest.mark.django_db
class TestRefusals:
    def test_target_without_bracket_size(self):
        source, _ = _source(2)
        target = _target(source)
        SoccerStageConfig.objects.filter(stage=target).update(se_bracket_size=None, rr_legs=1)
        with pytest.raises(AutoSeedError, match="no se_bracket_size"):
            auto_seed_from_source(Stage.objects.get(pk=target.pk))

    @pytest.mark.parametrize(
        ("where", "message"),
        [("other_league", "same league"), ("later", "before"), ("itself", "itself")],
    )
    def test_source_placement(self, where, message):
        source, _ = _source(2)
        if where == "other_league":
            target = _target(source, league=LeagueFactory(tournament=source.league.tournament))
        elif where == "later":
            target = _target(source, order=0)
        else:
            target = _target(source)
            _link(target, target)
        with pytest.raises(AutoSeedError, match=message):
            auto_seed_from_source(target)

    def test_source_entry_with_a_foreign_league_team(self):
        """bulk_create skips StageEntry.clean, so the service re-checks the league itself."""
        source, teams = _source(4)
        foreign = TeamFactory(league=LeagueFactory(), name="Foreign")
        source.entries.filter(team=teams[0]).update(team=foreign)
        target = _target(source)
        with pytest.raises(AutoSeedError, match="different league"):
            auto_seed_from_source(target)
        assert not target.entries.exists()


@pytest.mark.django_db(transaction=True)
class TestSeeding:
    @pytest.mark.parametrize("n_teams", [4, 6, 10])
    def test_seeds_the_top_n_in_rank_order(self, n_teams):
        source, _ = _source(n_teams)
        target = _target(source)
        result = auto_seed_from_source(target)
        entries = list(target.entries.order_by("seed").select_related("team"))
        assert result.entries == entries
        assert _seeded(result) == [("T1", 1), ("T2", 2), ("T3", 3), ("T4", 4)]
        assert all(e.status == StageEntry.Status.ACTIVE for e in entries)
        assert result.tied_at_cut == []
        target.soccer_config.refresh_from_db()
        assert target.soccer_config.auto_seeded_at is not None

    @pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores FOR UPDATE.")
    def test_concurrent_runs_serialise_on_the_target_lock(self):
        source, _ = _source(4)
        target = _target(source)
        errors = []
        barrier = threading.Barrier(2)

        def run():
            barrier.wait()
            try:
                auto_seed_from_source(target)
            except Exception as exc:
                errors.append(exc)
            finally:
                # Threads open their own connection; psycopg warns if it leaks.
                connections.close_all()

        threads = [threading.Thread(target=run) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert not errors, errors
        assert sorted(target.entries.values_list("seed", flat=True)) == [1, 2, 3, 4]


@pytest.mark.django_db(transaction=True)
class TestTieAtCut:
    def _snapshot(self, tied, qualifying):
        return ConfirmedCutSnapshot(
            cut_position=2,
            tied_ids=frozenset(t.pk for t in tied),
            qualifying_ids=frozenset(t.pk for t in qualifying),
        )

    @pytest.mark.parametrize(
        ("tied", "qualifying"),
        [
            ((0, 1), (0, 1)),  # tied set changed
            ((0, 1, 2), (0, 2)),  # same tie, but a different pair would qualify
        ],
    )
    def test_stale_snapshot_raises_again(self, tied, qualifying):
        source, teams = _source(3, cycle=True)
        target = _target(source, size=2)
        snapshot = self._snapshot([teams[i] for i in tied], [teams[i] for i in qualifying])
        with pytest.raises(AutoSeedTieAtCut):
            auto_seed_from_source(target, confirm_cut=snapshot)
        assert not target.entries.exists()
