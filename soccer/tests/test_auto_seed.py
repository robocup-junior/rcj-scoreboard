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
    @pytest.mark.parametrize(
        ("stage_type", "config", "message"),
        [
            (STAGE_TYPE_ROUND_ROBIN, {"rr_legs": 1}, "single_elim"),
            (STAGE_TYPE_SWISS, {"swiss_rounds": 3}, "single_elim"),
            (STAGE_TYPE_SINGLE_ELIM, None, "SoccerStageConfig"),
            (STAGE_TYPE_SINGLE_ELIM, {"se_bracket_size": 4}, "seed_source_stage"),
        ],
    )
    def test_target_configuration(self, stage_type, config, message):
        target = StageFactory(stage_type=stage_type)
        if config is not None:
            SoccerStageConfigFactory(stage=target, **config)
        with pytest.raises(AutoSeedError, match=message):
            auto_seed_from_source(target)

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

    @pytest.mark.parametrize("scheduled", [True, False])
    def test_target_with_matches(self, scheduled):
        source, _ = _source(2)
        target = _target(source)
        match = MatchFactory(stage=target)
        if not scheduled:
            report_match(match, 1, 0)
        with pytest.raises(AutoSeedError, match="reset fixtures"):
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
        StageEntry.objects.filter(pk=entry.pk).update(frozen_at=timezone.now())
        with pytest.raises(AutoSeedError, match="frozen"):
            auto_seed_from_source(target)

    def test_source_with_scheduled_matches(self):
        source, _ = _source(2)
        MatchFactory(stage=source)
        with pytest.raises(AutoSeedError, match="scheduled"):
            auto_seed_from_source(_target(source, size=2))

    def test_supply_short_of_the_bracket_logs_and_refuses(self, caplog):
        source, _ = _source(3)
        with (
            caplog.at_level(logging.ERROR, logger="soccer.services.auto_seed"),
            pytest.raises(AutoSeedError, match=r"N=4.*A=3.*shrink"),
        ):
            auto_seed_from_source(_target(source))
        assert any("A=3" in r.message and "N=4" in r.message for r in caplog.records)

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

    def test_source_with_only_cancelled_matches_is_complete(self):
        source, _ = _source(2)
        Match.objects.filter(stage=source).update(
            status=Match.Status.CANCELLED,
            home_goals=None,
            away_goals=None,
            home_points=None,
            away_points=None,
        )
        assert len(auto_seed_from_source(_target(source, size=2)).entries) == 2

    def test_withdrawn_source_entries_still_count(self):
        source, teams = _source(4)
        source.entries.filter(team=teams[3]).update(status=StageEntry.Status.WITHDRAWN)
        result = auto_seed_from_source(_target(source))
        assert "T4" in {entry.team.name for entry in result.entries}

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

    def test_seeded_entries_are_audited_and_a_summary_is_logged(self, caplog):
        source, _ = _source(4)
        target = _target(source)
        user = UserFactory()
        with caplog.at_level(logging.INFO, logger="soccer.services.auto_seed"):
            auto_seed_from_source(target, actor=user)
        for entry in target.entries.all():
            created = LogEntry.objects.get_for_object(entry).get()
            assert created.action == LogEntry.Action.CREATE
            assert created.changes_dict["seed"] == ["None", str(entry.seed)]
            assert (created.actor_id, created.additional_data) == (user.pk, {"event": "auto_seed"})
        config = LogEntry.objects.get_for_object(target.soccer_config).latest("id")
        assert "auto_seeded_at" in config.changes_dict
        assert (config.actor_id, config.additional_data) == (user.pk, {"event": "auto_seed"})
        expected = [
            f"target={target.pk}",
            f"source={source.pk}",
            "N=4",
            "A=4",
            "tied_at_cut=0",
            "confirmed=False",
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

    def test_snapshot_without_a_tie_is_harmless(self):
        source, _ = _source(4)
        snapshot = ConfirmedCutSnapshot(4, frozenset(), frozenset())
        result = auto_seed_from_source(_target(source), confirm_cut=snapshot)
        assert len(result.entries) == 4
        assert result.tied_at_cut == []

    def test_tie_inside_the_qualifying_set_does_not_trigger(self):
        source, teams = _source(8)
        draw = Match.objects.get(stage=source, home_team=teams[1], away_team=teams[2])
        draw.home_goals = draw.away_goals = 0
        draw.save()
        result = auto_seed_from_source(_target(source, size=8))
        assert len(result.entries) == 8
        assert result.tied_at_cut == []
