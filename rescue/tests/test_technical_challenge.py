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
from django.urls import reverse

from core.tests.factories import StageFactory, TeamFactory, TournamentFactory, UserFactory
from rescue.constants import (
    RESCUE_APP_LABEL,
    RESCUE_STAGE_TYPE_LINE,
    RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE,
)
from rescue.technical_challenge import (
    RescueTechnicalChallengeScore,
)
from rescue.tests.views_helpers import _run_stage, _staff

pytestmark = pytest.mark.django_db


def _tc_stage(tournament=None, **overrides):
    return _run_stage(tournament, stage_type=RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE, **overrides)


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


@pytest.mark.sweep
def test_score_unique_per_stage_and_team():
    stage = _tc_stage()
    team = TeamFactory(league=stage.league)
    RescueTechnicalChallengeScore.objects.create(stage=stage, team=team, score=Decimal(5))
    with pytest.raises(IntegrityError):
        RescueTechnicalChallengeScore.objects.create(stage=stage, team=team, score=Decimal(7))


# ---------------------------------------------------------------------------
# RescueTechnicalChallengeScoreView
# ---------------------------------------------------------------------------


def test_the_score_view_lists_the_teams_saves_all_scores_in_one_post_and_is_the_committees(client):
    tournament = TournamentFactory(is_public=True)
    stage = _tc_stage(tournament)
    league = stage.league
    url = _stage_technical_challenge_url(tournament, league, stage)
    team_a, team_b, team_c = (
        TeamFactory(league=league, name=n) for n in ("Alpha", "Beta", "Gamma")
    )
    client.force_login(_staff(tournament, "rescue.committee"))

    resp = client.get(url)
    assert resp.status_code == 200
    assert b"Alpha" in resp.content

    resp = client.post(url, data={f"score_{team_a.id}": "30", f"score_{team_b.id}": "45.5"})
    assert resp.status_code == 302
    score = RescueTechnicalChallengeScore.objects
    assert score.get(stage=stage, team=team_a).score == Decimal("30")
    assert score.get(stage=stage, team=team_b).score == Decimal("45.5")
    # a team left blank has no score (not a 0), and its field stays blank
    assert not score.filter(stage=stage, team=team_c).exists()
    form = client.get(url).context["form"]
    assert form[f"score_{team_c.id}"].value() is None
    # a new post overwrites the old score, 0 is a score, blank takes one away
    client.post(url, data={f"score_{team_a.id}": "99", f"score_{team_c.id}": "0"})
    assert dict(score.filter(stage=stage).values_list("team__name", "score")) == {
        "Alpha": 99,
        "Gamma": 0,
    }

    # another stage type has no such page
    line = _run_stage(tournament, league=league)
    resp = client.get(_stage_technical_challenge_url(tournament, league, line))
    assert resp.status_code == 404

    # Logged in but no TournamentMembership role -> exercises the role
    # check (403), not the visibility (404) or login-redirect (302) gates.
    client.force_login(UserFactory())
    resp = client.post(url, data={f"score_{team_c.id}": "50"})
    assert resp.status_code == 403
    assert score.get(stage=stage, team=team_c).score == 0  # as the committee left it
