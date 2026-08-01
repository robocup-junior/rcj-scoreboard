"""Regression tests for Rescue ranking computation and the ranking view.

Ports the algorithm in the *current* CMS source
(``rcj-rescue-cms-1/routes/api/ranking.js``): adjustment applied on read,
per-normalization-group max-score normalization, best-N selection with a
(score, time) tiebreak, and disclose-gated visibility.
"""

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError

from core.models import TournamentMembership
from core.tests.factories import (
    StageFactory,
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from rescue.constants import RESCUE_APP_LABEL
from rescue.models import RescueRankingConfig, RescueRun
from rescue.ranking import compute_ranking, effective_score
from rescue.tests.factories import RescueRunFactory
from rescue.tests.test_views import _member, _run_stage

pytestmark = pytest.mark.django_db


def _stage_ranking_url(tournament, league, stage):
    from django.urls import reverse

    return reverse(
        "rescue:stage_ranking",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


# ---------------------------------------------------------------------------
# effective_score / compute_ranking (pure service)
# ---------------------------------------------------------------------------


def test_effective_score_applies_adjustment_percentage():
    run = RescueRun(score=100, adjustment=10)
    assert effective_score(run) == Decimal(110)

    run = RescueRun(score=100, adjustment=-25)
    assert effective_score(run) == Decimal(75)

    run = RescueRun(score=50, adjustment=0)
    assert effective_score(run) == Decimal(50)


def test_compute_ranking_sum_of_best_n_uses_only_the_top_n_runs():
    stage = _run_stage()
    team = TeamFactory(league=stage.league)
    RescueRunFactory(stage=stage, team=team, score=10, adjustment=0)
    RescueRunFactory(stage=stage, team=team, score=30, adjustment=0)
    RescueRunFactory(stage=stage, team=team, score=20, adjustment=0)
    config = RescueRankingConfig(mode=RescueRankingConfig.Mode.SUM_OF_BEST_N_GAMES, best_n=2)

    rows, mode, best_n = compute_ranking(stage, config=config)
    assert mode == RescueRankingConfig.Mode.SUM_OF_BEST_N_GAMES
    assert best_n == 2
    assert len(rows) == 1
    row = rows[0]
    assert row.final_score == Decimal(50)  # 30 + 20, the 10 is dropped
    used = [g for g in row.games if g.used]
    assert len(used) == 2
    assert {int(g.effective_score) for g in used} == {30, 20}


def test_compute_ranking_breaks_score_ties_by_faster_time():
    stage = _run_stage()
    team = TeamFactory(league=stage.league)
    slow = RescueRunFactory(stage=stage, team=team, score=50, time_seconds=120)
    fast = RescueRunFactory(stage=stage, team=team, score=50, time_seconds=60)
    config = RescueRankingConfig(mode=RescueRankingConfig.Mode.SUM_OF_BEST_N_GAMES, best_n=1)

    rows, _, _ = compute_ranking(stage, config=config)
    used_run = next(g.run for g in rows[0].games if g.used)
    assert used_run.pk == fast.pk
    assert used_run.pk != slow.pk


def test_compute_ranking_applies_adjustment_before_ranking():
    stage = _run_stage()
    team_a = TeamFactory(league=stage.league, name="A")
    team_b = TeamFactory(league=stage.league, name="B")
    RescueRunFactory(stage=stage, team=team_a, score=100, adjustment=0)  # effective 100
    RescueRunFactory(stage=stage, team=team_b, score=100, adjustment=-50)  # effective 50
    config = RescueRankingConfig(mode=RescueRankingConfig.Mode.SUM_OF_BEST_N_GAMES, best_n=1)

    rows, _, _ = compute_ranking(stage, config=config)
    assert rows[0].team == team_a
    assert rows[0].final_score == Decimal(100)
    assert rows[1].team == team_b
    assert rows[1].final_score == Decimal(50)


def test_compute_ranking_normalized_mode_scales_by_group_max():
    stage = _run_stage()
    team_a = TeamFactory(league=stage.league, name="A")
    team_b = TeamFactory(league=stage.league, name="B")
    # Group "G1": max score is 200 (team_a). team_b's 100 normalizes to 0.5.
    RescueRunFactory(stage=stage, team=team_a, score=200, normalization_group="G1")
    RescueRunFactory(stage=stage, team=team_b, score=100, normalization_group="G1")
    config = RescueRankingConfig(
        mode=RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES, best_n=5
    )

    rows, mode, _ = compute_ranking(stage, config=config)
    assert mode == RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES
    row_a = next(r for r in rows if r.team == team_a)
    row_b = next(r for r in rows if r.team == team_b)
    assert row_a.final_score == Decimal(1)
    assert row_b.final_score == Decimal("0.5")


def test_compute_ranking_normalized_group_max_is_zero_normalizes_to_zero():
    stage = _run_stage()
    team = TeamFactory(league=stage.league)
    RescueRunFactory(stage=stage, team=team, score=0, normalization_group="G1")
    config = RescueRankingConfig(
        mode=RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES, best_n=5
    )

    rows, _, _ = compute_ranking(stage, config=config)
    assert rows[0].final_score == Decimal(0)


def test_compute_ranking_mean_uses_actual_game_count_not_best_n():
    """A team with fewer runs than best_n still gets a correct mean (source:
    ``gameSum.normalizedScoreMean = gameSum.normalizedScore / bestRuns.length``,
    dividing by the actual selected count, not the configured N)."""
    stage = _run_stage()
    team = TeamFactory(league=stage.league)
    RescueRunFactory(stage=stage, team=team, score=100, normalization_group="G1")
    config = RescueRankingConfig(
        mode=RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES, best_n=20
    )

    rows, _, _ = compute_ranking(stage, config=config)
    assert rows[0].final_score == Decimal(1)  # mean of [1.0], not 1.0/20


def test_compute_ranking_excludes_runs_without_a_team():
    stage = _run_stage()
    RescueRunFactory(stage=stage, team=None, score=999)
    config = RescueRankingConfig(mode=RescueRankingConfig.Mode.SUM_OF_BEST_N_GAMES, best_n=1)

    rows, _, _ = compute_ranking(stage, config=config)
    assert rows == []


def test_compute_ranking_defaults_when_no_config():
    stage = _run_stage()
    team = TeamFactory(league=stage.league)
    RescueRunFactory(stage=stage, team=team, score=10)

    rows, mode, best_n = compute_ranking(stage, config=None)
    assert mode == RescueRankingConfig.Mode.SUM_OF_BEST_N_GAMES
    assert best_n == 20
    assert len(rows) == 1


def test_ranking_config_rejects_non_run_stage():
    stage = StageFactory(league_app=RESCUE_APP_LABEL, stage_type="technical_challenge")
    config = RescueRankingConfig(stage=stage)
    with pytest.raises(ValidationError):
        config.full_clean()


def test_compute_ranking_games_document_challenge_mode_blends_game_document_and_challenge():
    from rescue.constants import RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
    from rescue.technical_challenge import RescueTechnicalChallengeScore

    stage = _run_stage()
    league = stage.league
    team_a = TeamFactory(league=league, name="A")
    team_b = TeamFactory(league=league, name="B")
    RescueRunFactory(stage=stage, team=team_a, score=100, adjustment=0, normalization_group="G")
    RescueRunFactory(stage=stage, team=team_b, score=50, adjustment=0, normalization_group="G")

    tc_stage = StageFactory(
        league=league, league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
    )
    RescueTechnicalChallengeScore.objects.create(stage=tc_stage, team=team_a, score=20)
    RescueTechnicalChallengeScore.objects.create(stage=tc_stage, team=team_b, score=100)

    config = RescueRankingConfig(mode=RescueRankingConfig.Mode.GAMES_DOCUMENT_CHALLENGE, best_n=5)
    rows, mode, _best_n = compute_ranking(stage, config=config)

    assert mode == RescueRankingConfig.Mode.GAMES_DOCUMENT_CHALLENGE
    row_a = next(r for r in rows if r.team == team_a)
    row_b = next(r for r in rows if r.team == team_b)
    # game: group max 100 -> A normalizes to 1.0, B to 0.5.
    # challenge: league max raw 100 -> A (raw 20) normalizes to 0.2, B (raw 100) to 1.0.
    # document score is 0 for both (no document review configured for the league).
    # blend is 0.6 * game + 0.2 * document + 0.2 * challenge.
    assert row_a.final_score == Decimal("0.6") * Decimal(1) + Decimal("0.2") * Decimal("0.2")
    assert row_b.final_score == Decimal("0.6") * Decimal("0.5") + Decimal("0.2") * Decimal(1)


# ---------------------------------------------------------------------------
# RescueRankingView
# ---------------------------------------------------------------------------


def test_ranking_view_renders_standings_for_member(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    team = TeamFactory(league=stage.league, name="Alpha")
    RescueRunFactory(stage=stage, team=team, score=50)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_stage_ranking_url(tournament, stage.league, stage))
    assert resp.status_code == 200
    assert b"Alpha" in resp.content


def test_ranking_view_hides_undisclosed_ranking_from_anonymous_on_public_tournament(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    RescueRankingConfig.objects.create(stage=stage, disclose=False)

    resp = client.get(_stage_ranking_url(tournament, stage.league, stage))
    assert resp.status_code == 404


def test_ranking_view_shows_disclosed_ranking_to_anonymous(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    RescueRankingConfig.objects.create(stage=stage, disclose=True)
    team = TeamFactory(league=stage.league, name="PublicTeam")
    RescueRunFactory(stage=stage, team=team, score=10)

    resp = client.get(_stage_ranking_url(tournament, stage.league, stage))
    assert resp.status_code == 200
    assert b"PublicTeam" in resp.content


def test_ranking_view_undisclosed_still_visible_to_members(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    RescueRankingConfig.objects.create(stage=stage, disclose=False)
    user = UserFactory()
    TournamentMembershipFactory(
        user=user, tournament=tournament, role=TournamentMembership.Role.EDITOR
    )
    client.force_login(user)

    resp = client.get(_stage_ranking_url(tournament, stage.league, stage))
    assert resp.status_code == 200


def test_ranking_view_host_can_save_settings(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.HOST))

    resp = client.post(
        _stage_ranking_url(tournament, stage.league, stage),
        {
            "mode": RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES,
            "best_n": 5,
            "disclose": "on",
        },
    )
    assert resp.status_code in (302, 303)
    config = RescueRankingConfig.objects.get(stage=stage)
    assert config.mode == RescueRankingConfig.Mode.MEAN_OF_NORMALIZED_BEST_N_GAMES
    assert config.best_n == 5
    assert config.disclose is True


def test_ranking_view_non_host_cannot_save_settings(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.post(
        _stage_ranking_url(tournament, stage.league, stage),
        {"mode": RescueRankingConfig.Mode.SUM_OF_BEST_N_GAMES, "best_n": 5},
    )
    assert resp.status_code == 403
    assert not RescueRankingConfig.objects.filter(stage=stage).exists()


# ---------------------------------------------------------------------------
# RescueRankingPrintView
# ---------------------------------------------------------------------------


def _stage_ranking_print_url(tournament, league, stage):
    from django.urls import reverse

    return reverse(
        "rescue:stage_ranking_print",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


def test_ranking_print_view_shows_disclosed_ranking_to_anonymous(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    RescueRankingConfig.objects.create(stage=stage, disclose=True)
    team = TeamFactory(league=stage.league, name="PublicTeam")
    RescueRunFactory(stage=stage, team=team, score=10)

    resp = client.get(_stage_ranking_print_url(tournament, stage.league, stage))
    assert resp.status_code == 200
    assert b"PublicTeam" in resp.content
    # standalone document: no app shell/sidebar chrome leaking in.
    assert b"app-sidebar" not in resp.content


def test_ranking_print_view_hides_undisclosed_ranking_from_anonymous(client):
    tournament = TournamentFactory(is_public=True)
    stage = _run_stage(tournament)
    RescueRankingConfig.objects.create(stage=stage, disclose=False)

    resp = client.get(_stage_ranking_print_url(tournament, stage.league, stage))
    assert resp.status_code == 404


def test_ranking_print_view_undisclosed_still_visible_to_members(client):
    tournament = TournamentFactory(is_public=False)
    stage = _run_stage(tournament)
    team = TeamFactory(league=stage.league, name="MemberTeam")
    RescueRunFactory(stage=stage, team=team, score=10)
    client.force_login(_member(tournament, TournamentMembership.Role.EDITOR))

    resp = client.get(_stage_ranking_print_url(tournament, stage.league, stage))
    assert resp.status_code == 200
    assert b"MemberTeam" in resp.content
