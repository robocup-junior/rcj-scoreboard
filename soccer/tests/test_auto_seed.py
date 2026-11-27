"""soccer.services.auto_seed: seed an SE stage from its source stage's standings."""

import logging
import threading

import pytest
from auditlog.models import LogEntry
from django.db import connection, connections
from django.utils import timezone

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
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
)
from soccer.results.standings import Row
from soccer.services import AutoSeedError, AutoSeedTieAtCut, ConfirmedCutSnapshot
from soccer.services.auto_seed import _detect_cut_tie, auto_seed_from_source, target_capacity
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match
from tests.audit_guard import unlogged_writes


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
        (_rows(("A", 9, 3), ("B", 6, 2), ("C", 6, 2, True), ("D", 0, -4)), 2, "BC"),
        (_rows(("A", 9, 3), ("B", 6, 2), ("C", 6, 2), ("D", 0, -4)), 2, ""),  # H2H decided it
        (
            _rows(("A", 9, 3), ("B", 4, 0), ("C", 4, 0, True), ("D", 4, 0, True), ("E", 0, -3)),
            3,
            "BCD",
        ),
        # A page playoff cuts at 3: the tie sits across the 3rd/4th boundary.
        (_rows(("A", 9, 3), ("B", 6, 1), ("C", 4, 0), ("D", 4, 0, True), ("E", 0, -3)), 3, "CD"),
    ],
)
def test_detect_cut_tie(rows, n, tied):
    assert "".join(_detect_cut_tie(rows, n=n)) == tied


def _link(target, source):
    config = SoccerStageConfig.objects.get(stage=target)
    config.seed_source_stage = source
    config.save()


def _target(source, size=4, *, league=None, order=None, **config):
    target = StageFactory(
        stage_type=STAGE_TYPE_SINGLE_ELIM,
        league=league or source.league,
        order=source.order + 1 if order is None else order,
    )
    SoccerStageConfigFactory(stage=target, se_bracket_size=size, **config)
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
        with unlogged_writes("test data: a config no form would save"):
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

    @pytest.mark.parametrize("status", [StageEntry.Status.ADVANCED, StageEntry.Status.ELIMINATED])
    def test_target_with_pipeline_entries(self, status):
        source, _ = _source(2)
        target = _target(source)
        StageEntryFactory(stage=target, status=status)
        with pytest.raises(AutoSeedError, match=status.value):
            auto_seed_from_source(target)

    def test_target_with_frozen_entries(self):
        source, _ = _source(2)
        target = _target(source)
        entry = StageEntryFactory(stage=target)
        with unlogged_writes("test data: a frozen entry"):
            StageEntry.objects.filter(pk=entry.pk).update(frozen_at=timezone.now())
        with pytest.raises(AutoSeedError, match="frozen"):
            auto_seed_from_source(target)

    def test_source_entry_with_a_foreign_league_team(self):
        """bulk_create skips StageEntry.clean, so the service re-checks the league itself."""
        source, teams = _source(4)
        foreign = TeamFactory(league=LeagueFactory(), name="Foreign")
        with unlogged_writes("test data: a team from another league"):
            source.entries.filter(team=teams[0]).update(team=foreign)
        target = _target(source)
        with pytest.raises(AutoSeedError, match="not in"):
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

    @pytest.mark.parametrize(("size", "third"), [(3, False), (4, True)])
    def test_seeds_a_page_playoff_with_three_or_four_teams(self, size, third):
        source, _ = _source(6)
        target = _target(source, size=size, knockout_format="page_playoff", third_place_match=third)
        result = auto_seed_from_source(target)
        assert [name for name, _seed in _seeded(result)] == [f"T{i}" for i in range(1, size + 1)]

    def test_source_with_only_cancelled_matches_is_complete(self):
        source, _ = _source(2)
        with unlogged_writes("test data: cancelled matches"):
            Match.objects.filter(stage=source).update(
                status=Match.Status.CANCELLED,
                home_goals=None,
                away_goals=None,
                home_points=None,
                away_points=None,
            )
        assert len(auto_seed_from_source(_target(source, size=2)).entries) == 2

    def test_rerun_replaces_entries_and_follows_new_results(self):
        source, teams = _source(4)
        target = _target(source)
        StageEntryFactory(stage=target, team=TeamFactory(league=target.league, name="Extra"))
        auto_seed_from_source(target)
        assert "Extra" not in set(target.entries.values_list("team__name", flat=True))

        flipped = Match.objects.get(stage=source, home_team=teams[0], away_team=teams[1])
        flipped.home_goals, flipped.away_goals = 0, 1
        flipped.home_points = flipped.away_points = None
        flipped.save()
        result = auto_seed_from_source(target)
        assert _seeded(result)[0] == ("T2", 1)
        assert target.entries.count() == 4

    def test_bulk_create_audits_each_entry_and_logs_a_summary(self, caplog):
        source, _ = _source(4)
        target = _target(source)
        user = UserFactory()
        with caplog.at_level(logging.INFO, logger="soccer.services.auto_seed"):
            auto_seed_from_source(target, actor=user)
        (created,) = LogEntry.objects.get_for_object(target.entries.first())
        assert (created.action, created.actor) == (LogEntry.Action.CREATE, user)
        expected = [
            f"target={target.pk}",
            f"source={source.pk}",
            "selected=4",
            f"actor={user.username}",
        ]
        assert any(all(part in r.message for part in expected) for r in caplog.records)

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

    def test_raises_without_confirmation(self):
        source, _ = _source(3, cycle=True)
        target = _target(source, size=2)
        with pytest.raises(AutoSeedTieAtCut) as exc:
            auto_seed_from_source(target)
        assert {t.name for t in exc.value.tied_teams} == {"A", "B", "C"}
        assert exc.value.cut_position == 2
        assert not target.entries.exists()

    def test_matching_snapshot_seeds_by_fallback_order(self):
        source, (a, b, c) = _source(3, cycle=True)
        snapshot = self._snapshot([a, b, c], [a, b])
        result = auto_seed_from_source(_target(source, size=2), confirm_cut=snapshot)
        assert _seeded(result) == [("A", 1), ("B", 2)]
        assert len(result.tied_at_cut) == 3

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


def _typed_target(source, stage_type, **config):
    target = StageFactory(stage_type=stage_type, league=source.league, order=source.order + 1)
    SoccerStageConfigFactory(stage=target, **config)
    _link(target, source)
    return target


@pytest.mark.django_db
class TestAnyTargetType:
    @pytest.mark.parametrize(
        ("stage_type", "config"),
        [(STAGE_TYPE_SWISS, {"swiss_rounds": 2}), (STAGE_TYPE_ROUND_ROBIN, {"rr_legs": 1})],
    )
    def test_takes_every_source_team_ranked(self, stage_type, config):
        source, _ = _source(5)
        target = _typed_target(source, stage_type, **config)
        result = auto_seed_from_source(target)
        assert _seeded(result) == [(f"T{i}", i) for i in range(1, 6)]

    def test_the_receiving_stage_caps_the_capacity_with_its_last_place(self):
        source, _ = _source(5)
        target = _typed_target(source, STAGE_TYPE_SWISS, swiss_rounds=2, takes_to_place=3)
        assert [name for name, _ in _seeded(auto_seed_from_source(target))] == ["T1", "T2", "T3"]

    def test_the_receiving_stage_takes_its_own_places(self):
        source, _ = _source(8)
        target = _typed_target(
            source, STAGE_TYPE_SWISS, swiss_rounds=2, takes_from_place=5, takes_to_place=8
        )
        result = auto_seed_from_source(target)
        assert _seeded(result) == [("T5", 1), ("T6", 2), ("T7", 3), ("T8", 4)]

    def test_withdrawn_source_teams_are_left_out(self):
        source, teams = _source(4)
        entry = source.entries.get(team=teams[0])
        entry.status = StageEntry.Status.WITHDRAWN
        entry.save()
        target = _typed_target(source, STAGE_TYPE_SWISS, swiss_rounds=1)
        assert [name for name, _ in _seeded(auto_seed_from_source(target))] == ["T2", "T3", "T4"]

    def test_a_last_place_above_the_supply_seeds_the_fewer_teams(self):
        source, _ = _source(3)
        target = _typed_target(source, STAGE_TYPE_SWISS, swiss_rounds=1, takes_to_place=5)
        assert [name for name, _ in _seeded(auto_seed_from_source(target))] == ["T1", "T2", "T3"]


@pytest.mark.django_db
class TestSourceRanking:
    def test_a_finished_knockout_seeds_by_bracket_placement_not_standings(self):
        from soccer.tests.test_ranking import knockout

        ko = knockout(4)
        ko.play(upsets={"SF2", "F"})  # 3 wins the final over 1; 2 beats 4 for third place
        third_place = ko.stage.matches.filter(is_bye=False).order_by("sequence").last()
        winner_is_home = third_place.home_team_id == ko.team[2].pk
        report_match(third_place, *((9, 0) if winner_is_home else (0, 9)))
        # By wins and goal difference the third-place winner (2) is ahead of the losing finalist (1).
        from soccer.results import standings

        assert [r.team.pk for r in standings.compute(ko.stage)][:3] != [
            ko.team[3].pk,
            ko.team[1].pk,
            ko.team[2].pk,
        ]
        result = auto_seed_from_source(_target(ko.stage, size=2))
        assert [e.team_id for e in result.entries] == [ko.team[3].pk, ko.team[1].pk]

    def test_a_round_robin_source_keeps_the_standings(self):
        source, teams = _source(4)
        result = auto_seed_from_source(_target(source, size=2))
        assert [e.team_id for e in result.entries] == [teams[0].pk, teams[1].pk]


@pytest.mark.django_db
class TestSourceWithoutMatches:
    def test_a_source_nobody_has_played_is_refused(self):
        source, _teams = _source(4)
        Match.objects.filter(stage=source).delete()
        with pytest.raises(AutoSeedError, match=r"no results yet.*by hand"):
            auto_seed_from_source(_target(source, size=2))

    def test_a_selection_is_refused_too(self):
        source, teams = _source(4)
        Match.objects.filter(stage=source).delete()
        with pytest.raises(AutoSeedError, match="no results yet"):
            auto_seed_from_source(
                _target(source, size=2), selected_team_ids=[t.pk for t in teams[:2]]
            )


@pytest.mark.django_db
class TestDefaultSource:
    def test_a_rescue_stage_has_no_implied_source_but_a_soccer_stage_does(self):
        from soccer.services.stage_source import default_source

        rescue = LeagueFactory(league_type="rescue")
        StageFactory(league=rescue, order=1)
        assert default_source(StageFactory(league=rescue, order=2)) is None
        league = LeagueFactory()
        first = StageFactory(league=league, order=1)
        assert default_source(StageFactory(league=league, order=2)) == first


@pytest.mark.django_db
def test_a_single_round_takes_exactly_its_size_from_the_source():
    source, _ = _source(8)
    target = _typed_target(
        source,
        STAGE_TYPE_SINGLE_ELIM,
        se_bracket_size=4,
        knockout_format="single_round",
        third_place_match=False,
    )
    assert target_capacity(target, source, [None] * 8) == 4
    assert [name for name, _ in _seeded(auto_seed_from_source(target))] == ["T1", "T2", "T3", "T4"]
