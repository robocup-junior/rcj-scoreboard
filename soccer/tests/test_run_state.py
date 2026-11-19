import pytest
from django.utils import timezone

from core.models import Stage
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    StageRoundFactory,
    TeamFactory,
    UserFactory,
)
from soccer import run_state
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.services.auto_seed import AutoSeedError, auto_seed_from_source
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory

pytestmark = pytest.mark.django_db
S = Match.Status


def _match(stage, kind="scheduled", *, home_goals=3, away_goals=0, **kwargs):
    """A match of ``kind``: a Match.Status value or ``"bye"``, with the fields its status needs."""
    if kind == "bye":
        return MatchFactory(stage=stage, is_bye=True, away_team=None, **kwargs)
    if kind in (S.COMPLETED, S.FORFEITED, S.WITHDRAWN_FORFEIT):
        kwargs.update(reported_by=UserFactory(), reported_at=timezone.now())
        kwargs.update(home_goals=home_goals, away_goals=away_goals)
    if kind in (S.FORFEITED, S.WITHDRAWN_FORFEIT):
        kwargs.update(home_points=stage.league.tournament.points_win, away_points=0)
    if kind == S.WITHDRAWN_FORFEIT:
        kwargs.update(home_goals=0, away_goals=0)
    return MatchFactory(stage=stage, status=kind, **kwargs)


def _played(stage, home, away, home_goals, away_goals, **kwargs):
    return _match(
        stage,
        S.COMPLETED,
        home_team=home,
        away_team=away,
        home_goals=home_goals,
        away_goals=away_goals,
        **kwargs,
    )


@pytest.mark.parametrize(
    "stages, expected",
    [
        ([(Stage.Status.OPEN, [S.SCHEDULED]), (Stage.Status.OPEN, [S.SCHEDULED])], 0),
        ([(Stage.Status.COMPLETE, [S.COMPLETED]), (Stage.Status.COMPLETE, [S.COMPLETED])], 1),
        ([(Stage.Status.OPEN, [S.COMPLETED])], 0),
    ],
)
def test_current_stage_for_league(stages, expected):
    league = LeagueFactory()
    created = []
    for order, (status, kinds) in enumerate(stages):
        stage = StageFactory(league=league, order=order, status=status)
        for kind in kinds:
            _match(stage, kind)
        created.append(stage)
    got = run_state.current_stage_for_league(league)
    assert got == (None if expected is None else created[expected])


def _entered(stage, n, **entry_kwargs):
    teams = [TeamFactory(league=stage.league) for _ in range(n)]
    for team in teams:
        StageEntryFactory(stage=stage, team=team, **entry_kwargs)
    return teams


def test_round_robin_multi_group_standings():
    stage = StageFactory(stage_type=STAGE_TYPE_ROUND_ROBIN)
    for group in (1, 2):
        home, away = _entered(stage, 2, group=group)
        _played(stage, home, away, 2, 0, group=group)
    rs = run_state.get_stage_run_state(stage)
    assert sorted(rs.standings_by_group) == [1, 2]
    assert all(len(rows) == 2 for rows in rs.standings_by_group.values())
    assert len(rs.standings_overall) == 4


@pytest.mark.parametrize("group", [1])
def test_swiss_standings_never_grouped(group):
    stage = StageFactory(stage_type=STAGE_TYPE_SWISS)
    t1, t2 = _entered(stage, 2, group=group)
    _played(stage, t1, t2, 1, 0, stage_round=StageRoundFactory(stage=stage, index=1))
    rs = run_state.get_stage_run_state(stage)
    assert len(rs.standings_overall) == 2
    assert rs.standings_by_group == {}


def _complete_rr_source(source, n_teams=4):
    """Full round robin where earlier teams beat later ones, so ranks follow creation order."""
    teams = _entered(source, n_teams)
    for i, home in enumerate(teams):
        for j in range(i + 1, n_teams):
            _played(source, home, teams[j], n_teams - i, j)
    return teams


def _se_target(source, *, order=1, bracket_size=4, seed_from=None):
    target = StageFactory(league=source.league, order=order, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(
        stage=target,
        se_bracket_size=bracket_size,
        seed_source_stage=seed_from or source,
    )
    return target


def _ready_target(source, **kwargs):
    _complete_rr_source(source)
    return _se_target(source, **kwargs)


def test_under_supply_never_blocks_and_carries_a_hint():
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = _ready_target(source, bracket_size=8)
    rs = run_state.get_stage_run_state(source)
    assert (rs.next_stage, rs.next_stage_eligible, rs.ineligibility_reason) == (target, True, None)
    assert rs.fewer_qualify == "Fewer qualify than planned: 4 of 8."
    assert len(auto_seed_from_source(target).entries) == 4


def test_eligible_source_is_accepted_by_auto_seed():
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    target = _ready_target(source)
    rs = run_state.get_stage_run_state(source)
    assert (rs.next_stage, rs.next_stage_eligible, rs.ineligibility_reason) == (target, True, None)
    result = auto_seed_from_source(target)
    assert [e.seed for e in result.entries] == [1, 2, 3, 4]
    assert result.tied_at_cut == []


@pytest.mark.parametrize(
    ("stage_type", "config"), [("swiss", {"swiss_rounds": 2}), ("round_robin", {"rr_legs": 1})]
)
def test_swiss_and_round_robin_targets_take_every_source_team(stage_type, config):
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    _complete_rr_source(source)
    target = StageFactory(league=source.league, order=1, stage_type=stage_type)
    SoccerStageConfigFactory(stage=target, seed_source_stage=source, **config)
    rs = run_state.get_stage_run_state(source)
    assert (rs.next_stage_eligible, rs.ineligibility_reason) == (True, None)
    assert rs.cut.capacity == 4 and not rs.cut.nonqualifying_team_ids
    assert [e.seed for e in auto_seed_from_source(target).entries] == [1, 2, 3, 4]


def test_single_elim_source_keeps_parity():
    league = LeagueFactory()
    source = StageFactory(league=league, order=0, stage_type=STAGE_TYPE_SINGLE_ELIM)
    SoccerStageConfigFactory(stage=source, se_bracket_size=4)
    teams = [TeamFactory(league=league) for _ in range(4)]
    for seed, team in enumerate(teams, start=1):
        StageEntryFactory(stage=source, team=team, seed=seed)
    _played(source, teams[0], teams[1], 2, 1)
    _played(source, teams[2], teams[3], 1, 0)
    target = _se_target(source)
    if run_state.get_stage_run_state(source).next_stage_eligible:
        assert len(auto_seed_from_source(target).entries) == 4
    else:
        with pytest.raises(AutoSeedError):
            auto_seed_from_source(target)


@pytest.mark.parametrize(
    "n_teams, bracket_size, qualifying, nonqualifying",
    [(4, 4, 4, 0), (3, 8, 3, 0)],
)
def test_cut_splits_standings_at_bracket_size(n_teams, bracket_size, qualifying, nonqualifying):
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    _complete_rr_source(source, n_teams)
    _se_target(source, bracket_size=bracket_size)
    rs = run_state.get_stage_run_state(source)
    ranked = tuple(r.team.id for r in rs.standings_overall)
    assert rs.cut == run_state.CutInfo(
        capacity=bracket_size,
        qualifying_team_ids=ranked[:qualifying],
        nonqualifying_team_ids=ranked[qualifying:],
        tied_team_ids=(),
        tie_at_cut=False,
    )
    assert len(rs.cut.nonqualifying_team_ids) == nonqualifying
    # A short supply still projects a cut and never blocks; it carries a hint.
    assert rs.next_stage_eligible is True
    assert (rs.fewer_qualify == "") is (n_teams >= bracket_size)


def test_tie_at_cut_reported_when_fallback_separates_teams():
    source = StageFactory(league=LeagueFactory(), order=0, stage_type=STAGE_TYPE_ROUND_ROBIN)
    t0, t1, t2, t3 = _entered(source, 4)
    for home, away, hg, ag in [
        (t0, t1, 3, 0),
        (t0, t2, 3, 0),
        (t0, t3, 3, 0),
        (t1, t3, 2, 0),
        (t2, t3, 2, 0),
        (t1, t2, 1, 1),
    ]:
        _played(source, home, away, hg, ag)
    _se_target(source, bracket_size=2)
    rs = run_state.get_stage_run_state(source)
    assert (
        rs.standings_overall[1].resolved_by_fallback or rs.standings_overall[2].resolved_by_fallback
    )
    assert rs.cut.tie_at_cut is True
    assert set(rs.cut.tied_team_ids) == {t1.id, t2.id}


def test_only_single_elim_stages_carry_a_final_ranking():
    from soccer.tests.factories import make_soccer_stage

    knockout, _ = make_soccer_stage("single_elim", entries=2, se_bracket_size=2)
    league_table, _ = make_soccer_stage("round_robin", entries=2, rr_legs=1)
    assert run_state.get_stage_run_state(knockout).final_ranking is not None
    assert run_state.get_stage_run_state(knockout).standings_overall == []
    assert run_state.get_stage_run_state(league_table).final_ranking is None
