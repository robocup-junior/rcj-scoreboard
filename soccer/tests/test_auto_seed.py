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
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
    SoccerStageConfig,
)
from soccer.results.standings import Row
from soccer.services import AutoSeedError, AutoSeedTieAtCut, ConfirmedCutSnapshot
from soccer.services.auto_seed import _detect_cut_tie, auto_seed_from_source, target_capacity
from soccer.tests.auto_seed_helpers import _link, _source, _target
from soccer.tests.factories import SoccerStageConfigFactory, report_match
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


def _seeded(result):
    return [(entry.team.name, entry.seed) for entry in result.entries]


@pytest.mark.django_db
def test_refusals():
    source, teams = _source(4)

    def refused(target, message):
        with pytest.raises(AutoSeedError, match=message):
            auto_seed_from_source(Stage.objects.get(pk=target.pk))
        assert not [e for e in target.entries.all() if e.seed], message

    target = _target(source)
    with unlogged_writes("test data: a config no form would save"):
        SoccerStageConfig.objects.filter(stage=target).update(se_bracket_size=None, rr_legs=1)
    refused(target, "no se_bracket_size")

    other_league = LeagueFactory(tournament=source.league.tournament)
    refused(_target(source, league=other_league), "same league")
    refused(_target(source, order=0), "before")
    itself = _target(source, order=4)
    _link(itself, itself)
    refused(itself, "itself")

    for order, status in ((5, StageEntry.Status.ADVANCED), (6, StageEntry.Status.ELIMINATED)):
        target = _target(source, order=order)
        StageEntryFactory(stage=target, status=status)
        refused(target, status.value)

    target = _target(source, order=7)
    entry = StageEntryFactory(stage=target)
    with unlogged_writes("test data: a frozen entry"):
        StageEntry.objects.filter(pk=entry.pk).update(frozen_at=timezone.now())
    refused(target, "frozen")

    # bulk_create skips StageEntry.clean, so the service re-checks the league itself.
    foreign = TeamFactory(league=LeagueFactory(), name="Foreign")
    with unlogged_writes("test data: a team from another league"):
        source.entries.filter(team=teams[0]).update(team=foreign)
    target = _target(source, order=8)
    refused(target, "not in")
    assert not target.entries.exists()


@pytest.mark.sweep
@pytest.mark.django_db
def test_seeds_the_top_n_audits_and_follows_new_results(caplog):
    source, teams = _source(6)
    target = _target(source)
    user = UserFactory()
    with caplog.at_level(logging.INFO, logger="soccer.services.auto_seed"):
        result = auto_seed_from_source(target, actor=user)
    entries = list(target.entries.order_by("seed").select_related("team"))
    assert result.entries == entries
    assert _seeded(result) == [("T1", 1), ("T2", 2), ("T3", 3), ("T4", 4)], "top n in rank order"
    assert all(e.status == StageEntry.Status.ACTIVE for e in entries)
    assert result.tied_at_cut == []
    target.soccer_config.refresh_from_db()
    assert target.soccer_config.auto_seeded_at is not None
    # bulk_create audits each entry and logs a summary.
    (created,) = LogEntry.objects.get_for_object(target.entries.first())
    assert (created.action, created.actor) == (LogEntry.Action.CREATE, user)
    expected = [
        f"target={target.pk}",
        f"source={source.pk}",
        "selected=4",
        f"actor={user.username}",
    ]
    assert any(all(part in r.message for part in expected) for r in caplog.records)

    for order, size, third in ((3, 3, False), (4, 4, True)):
        playoff = _target(
            source, order=order, size=size, knockout_format="page_playoff", third_place_match=third
        )
        names = [name for name, _seed in _seeded(auto_seed_from_source(playoff))]
        assert names == [f"T{i}" for i in range(1, size + 1)], f"page playoff of {size}"

    # A rerun replaces the entries and follows new results.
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


@pytest.mark.sweep
@pytest.mark.django_db
def test_source_with_only_cancelled_matches_is_complete():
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


@pytest.mark.sweep
@pytest.mark.django_db(transaction=True)
@pytest.mark.skipif(connection.vendor != "postgresql", reason="SQLite ignores FOR UPDATE.")
def test_concurrent_runs_serialise_on_the_target_lock():
    """Two threads, two connections: needs committed rows, so it cannot use the test transaction."""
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


@pytest.mark.sweep
@pytest.mark.django_db
def test_a_tie_at_the_cut_needs_a_matching_confirmation():
    def snapshot(tied, qualifying):
        return ConfirmedCutSnapshot(
            cut_position=2,
            tied_ids=frozenset(t.pk for t in tied),
            qualifying_ids=frozenset(t.pk for t in qualifying),
        )

    source, (a, b, c) = _source(3, cycle=True)
    target = _target(source, size=2)
    with pytest.raises(AutoSeedTieAtCut) as exc:
        auto_seed_from_source(target)
    assert {t.name for t in exc.value.tied_teams} == {"A", "B", "C"}
    assert exc.value.cut_position == 2
    assert not target.entries.exists()

    # Stale: the tied set changed, or the same tie with a different pair qualifying.
    for tied, qualifying in (((a, b), (a, b)), ((a, b, c), (a, c))):
        with pytest.raises(AutoSeedTieAtCut):
            auto_seed_from_source(target, confirm_cut=snapshot(tied, qualifying))
        assert not target.entries.exists()

    result = auto_seed_from_source(target, confirm_cut=snapshot([a, b, c], [a, b]))
    assert _seeded(result) == [("A", 1), ("B", 2)], "seeds by fallback order"
    assert len(result.tied_at_cut) == 3


def _typed_target(source, stage_type, order=None, **config):
    target = StageFactory(
        stage_type=stage_type,
        league=source.league,
        order=source.order + 1 if order is None else order,
    )
    SoccerStageConfigFactory(stage=target, **config)
    _link(target, source)
    return target


@pytest.mark.sweep
@pytest.mark.django_db
def test_any_target_type_takes_the_ranked_source_teams():
    source, teams = _source(6)

    def names(target):
        return _seeded(auto_seed_from_source(target))

    assert names(_typed_target(source, STAGE_TYPE_SWISS, swiss_rounds=2)) == [
        (f"T{i}", i) for i in range(1, 7)
    ], "every source team ranked"
    capped = _typed_target(source, STAGE_TYPE_SWISS, 3, swiss_rounds=2, takes_to_place=3)
    assert [name for name, _ in names(capped)] == ["T1", "T2", "T3"], "capped by its last place"
    own_places = _typed_target(
        source, STAGE_TYPE_SWISS, 4, swiss_rounds=2, takes_from_place=4, takes_to_place=6
    )
    assert names(own_places) == [("T4", 1), ("T5", 2), ("T6", 3)]
    above = _typed_target(source, STAGE_TYPE_SWISS, 5, swiss_rounds=1, takes_to_place=9)
    assert len(names(above)) == 6, "a last place above the supply seeds the fewer teams"

    single_round = _typed_target(
        source,
        STAGE_TYPE_SINGLE_ELIM,
        6,
        se_bracket_size=4,
        knockout_format="single_round",
        third_place_match=False,
    )
    assert target_capacity(single_round, source, [None] * 6) == 4
    assert [name for name, _ in names(single_round)] == ["T1", "T2", "T3", "T4"]

    entry = source.entries.get(team=teams[0])
    entry.status = StageEntry.Status.WITHDRAWN
    entry.save()
    withdrawn = _typed_target(source, STAGE_TYPE_SWISS, 7, swiss_rounds=1)
    assert [name for name, _ in names(withdrawn)] == [f"T{i}" for i in range(2, 7)], "withdrawn"


@pytest.mark.sweep
@pytest.mark.django_db
def test_a_finished_knockout_seeds_by_bracket_placement_not_standings():
    from soccer.results import standings
    from soccer.tests.ranking_helpers import knockout

    ko = knockout(4)
    ko.play(upsets={"SF2", "F"})  # 3 wins the final over 1; 2 beats 4 for third place
    third_place = ko.stage.matches.filter(is_bye=False).order_by("sequence").last()
    winner_is_home = third_place.home_team_id == ko.team[2].pk
    report_match(third_place, *((9, 0) if winner_is_home else (0, 9)))
    # By wins and goal difference the third-place winner (2) is ahead of the losing finalist (1).
    assert [r.team.pk for r in standings.compute(ko.stage)][:3] != [
        ko.team[3].pk,
        ko.team[1].pk,
        ko.team[2].pk,
    ]
    result = auto_seed_from_source(_target(ko.stage, size=2))
    assert [e.team_id for e in result.entries] == [ko.team[3].pk, ko.team[1].pk]


@pytest.mark.sweep
@pytest.mark.django_db
def test_a_source_nobody_has_played_is_refused_and_so_is_a_selection():
    source, teams = _source(4)
    Match.objects.filter(stage=source).delete()
    with pytest.raises(AutoSeedError, match=r"no results yet.*by hand"):
        auto_seed_from_source(_target(source, size=2))
    with pytest.raises(AutoSeedError, match="no results yet"):
        auto_seed_from_source(
            _target(source, size=2, order=3), selected_team_ids=[t.pk for t in teams[:2]]
        )


@pytest.mark.sweep
@pytest.mark.django_db
def test_a_rescue_stage_has_no_implied_source_but_a_soccer_stage_does():
    from soccer.services.stage_source import default_source

    rescue = LeagueFactory(league_type="rescue")
    StageFactory(league=rescue, order=1)
    assert default_source(StageFactory(league=rescue, order=2)) is None
    league = LeagueFactory()
    first = StageFactory(league=league, order=1)
    assert default_source(StageFactory(league=league, order=2)) == first
