"""Regression tests for rescue.technical_challenge: model validation,
score normalization, and the score-entry view.

Ports the CMS source (`routes/api/ranking.js`'s `getTechnicalChallengeScore`,
`routes/api/technicalChallenge.js`) into a stage-scoped scoreboard-native
feature -- see `rescue/technical_challenge.py`'s module docstring.
"""

from decimal import Decimal

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.test import Client
from django.urls import reverse

from core.models import TournamentMembership
from core.tests.factories import StageFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.technical_challenge import (
    RescueTechnicalChallengeScore,
    compute_technical_challenge_score,
    compute_technical_challenge_scores,
)
from rescue.tests.test_views import _member, _rescue_league, _run_stage

pytestmark = pytest.mark.django_db


def _tc_stage(tournament=None, **overrides):
    league = overrides.pop("league", None) or _rescue_league(tournament or TournamentFactory())
    return StageFactory(
        league=league,
        league_app=RESCUE_APP_LABEL,
        stage_type=RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
        **overrides,
    )


def _stage_technical_challenge_url(tournament, league, stage):
    return reverse(
        "rescue:stage_technical_challenge",
        kwargs={"slug": tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
    )


# ---------------------------------------------------------------------------
# Model validation
# ---------------------------------------------------------------------------


def test_score_requires_technical_challenge_stage():
    stage = StageFactory(league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_LINE)
    team = TeamFactory(league=stage.league)
    score = RescueTechnicalChallengeScore(stage=stage, team=team, score=Decimal(5))
    with pytest.raises(ValidationError):
        score.full_clean()


def test_score_rejects_team_outside_stage_league():
    stage = _tc_stage()
    other_team = TeamFactory()  # different league entirely
    score = RescueTechnicalChallengeScore(stage=stage, team=other_team, score=Decimal(5))
    with pytest.raises(ValidationError):
        score.full_clean()


def test_score_accepts_matching_stage_and_team():
    stage = _tc_stage()
    team = TeamFactory(league=stage.league)
    score = RescueTechnicalChallengeScore(stage=stage, team=team, score=Decimal(5))
    score.full_clean()  # does not raise
    score.save()
    assert RescueTechnicalChallengeScore.objects.filter(stage=stage, team=team).exists()


def test_score_unique_per_stage_and_team():
    stage = _tc_stage()
    team = TeamFactory(league=stage.league)
    RescueTechnicalChallengeScore.objects.create(stage=stage, team=team, score=Decimal(5))
    with pytest.raises(IntegrityError):
        RescueTechnicalChallengeScore.objects.create(stage=stage, team=team, score=Decimal(7))


# ---------------------------------------------------------------------------
# compute_technical_challenge_scores / compute_technical_challenge_score
# ---------------------------------------------------------------------------


def test_scores_normalize_against_league_max():
    stage = _tc_stage()
    league = stage.league
    team_a = TeamFactory(league=league, name="A")
    team_b = TeamFactory(league=league, name="B")
    RescueTechnicalChallengeScore.objects.create(stage=stage, team=team_a, score=Decimal(50))
    RescueTechnicalChallengeScore.objects.create(stage=stage, team=team_b, score=Decimal(100))

    result = compute_technical_challenge_scores(stage)
    assert result[team_a.id] == {"raw": Decimal(50), "score": Decimal("0.5")}
    assert result[team_b.id] == {"raw": Decimal(100), "score": Decimal(1)}


def test_scores_treat_missing_row_as_zero():
    """A team with no RescueTechnicalChallengeScore row yet still appears,
    at raw 0 -- mirrors the source's auto-created score:0 row per team."""
    stage = _tc_stage()
    league = stage.league
    scored_team = TeamFactory(league=league, name="Scored")
    unscored_team = TeamFactory(league=league, name="Unscored")
    RescueTechnicalChallengeScore.objects.create(stage=stage, team=scored_team, score=Decimal(40))

    result = compute_technical_challenge_scores(stage)
    assert result[unscored_team.id] == {"raw": Decimal(0), "score": Decimal(0)}
    assert result[scored_team.id] == {"raw": Decimal(40), "score": Decimal(1)}


def test_scores_all_zero_normalizes_everyone_to_one():
    """Source quirk-to-keep: when every raw score in the league is 0
    (nobody scored yet), getTechnicalChallengeScore returns 1 for
    everyone rather than dividing by zero."""
    stage = _tc_stage()
    league = stage.league
    team_a = TeamFactory(league=league, name="A")
    team_b = TeamFactory(league=league, name="B")
    RescueTechnicalChallengeScore.objects.create(stage=stage, team=team_a, score=Decimal(0))

    result = compute_technical_challenge_scores(stage)
    assert result[team_a.id]["score"] == Decimal(1)
    assert result[team_b.id]["score"] == Decimal(1)


def test_compute_technical_challenge_score_for_team_and_league():
    stage = _tc_stage()
    league = stage.league
    team = TeamFactory(league=league)
    RescueTechnicalChallengeScore.objects.create(stage=stage, team=team, score=Decimal(20))

    assert compute_technical_challenge_score(team, league) == {
        "raw": Decimal(20),
        "score": Decimal(1),
    }


def test_compute_technical_challenge_score_without_any_stage_returns_zero():
    league = _rescue_league(TournamentFactory())
    team = TeamFactory(league=league)
    assert compute_technical_challenge_score(team, league) == {
        "raw": Decimal(0),
        "score": Decimal(0),
    }


# ---------------------------------------------------------------------------
# RescueTechnicalChallengeScoreView
# ---------------------------------------------------------------------------


def test_score_view_requires_editor_role(client):
    tournament = TournamentFactory(is_public=True)
    stage = _tc_stage(tournament)
    url = _stage_technical_challenge_url(tournament, stage.league, stage)
    resp = client.get(url)
    assert resp.status_code == 302  # anonymous -> login redirect


def test_score_view_renders_team_rows_for_editor(client):
    stage = _tc_stage()
    league = stage.league
    TeamFactory(league=league, name="Alpha")
    user = _member(league.tournament, TournamentMembership.Role.EDITOR)
    client.force_login(user)

    resp = client.get(_stage_technical_challenge_url(league.tournament, league, stage))
    assert resp.status_code == 200
    assert b"Alpha" in resp.content


def test_score_view_404s_for_non_technical_challenge_stage():
    stage = _run_stage()
    user = _member(stage.league.tournament, TournamentMembership.Role.EDITOR)
    client = Client()
    client.force_login(user)

    resp = client.get(_stage_technical_challenge_url(stage.league.tournament, stage.league, stage))
    assert resp.status_code == 404


def test_score_view_saves_all_team_scores_in_one_post(client):
    stage = _tc_stage()
    league = stage.league
    team_a = TeamFactory(league=league, name="A")
    team_b = TeamFactory(league=league, name="B")
    user = _member(league.tournament, TournamentMembership.Role.EDITOR)
    client.force_login(user)

    resp = client.post(
        _stage_technical_challenge_url(league.tournament, league, stage),
        data={f"score_{team_a.id}": "30", f"score_{team_b.id}": "45.5"},
    )
    assert resp.status_code == 302
    assert RescueTechnicalChallengeScore.objects.get(stage=stage, team=team_a).score == Decimal(
        "30"
    )
    assert RescueTechnicalChallengeScore.objects.get(stage=stage, team=team_b).score == Decimal(
        "45.5"
    )


def test_score_view_update_overwrites_existing_score(client):
    stage = _tc_stage()
    league = stage.league
    team = TeamFactory(league=league)
    RescueTechnicalChallengeScore.objects.create(stage=stage, team=team, score=Decimal(10))
    user = _member(league.tournament, TournamentMembership.Role.EDITOR)
    client.force_login(user)

    client.post(
        _stage_technical_challenge_url(league.tournament, league, stage),
        data={f"score_{team.id}": "99"},
    )
    assert RescueTechnicalChallengeScore.objects.get(stage=stage, team=team).score == Decimal(99)


def test_score_view_non_editor_cannot_post(client):
    tournament = TournamentFactory(is_public=True)
    stage = _tc_stage(tournament)
    league = stage.league
    team = TeamFactory(league=league)
    # Logged in but no TournamentMembership role -> exercises the role
    # check (403), not the visibility (404) or login-redirect (302) gates.
    user = UserFactory()
    client.force_login(user)

    resp = client.post(
        _stage_technical_challenge_url(league.tournament, league, stage),
        data={f"score_{team.id}": "50"},
    )
    assert resp.status_code == 403
    assert not RescueTechnicalChallengeScore.objects.filter(stage=stage, team=team).exists()
