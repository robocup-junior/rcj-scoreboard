"""Previous/next team, "Submit and next team" and the scoring aids the review page emits."""

import json
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
)
from tests.world import module_world

pytestmark = pytest.mark.django_db


def build_world():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    config = DocumentFactory(league=league, name="TDP", requirement="required")
    block = ReviewBlockFactory(document=config)
    question = ReviewQuestionFactory(review_block=block, scale_least=1, scale_most=6)
    leveled = ReviewQuestionFactory(
        review_block=block,
        required=False,
        levels=[
            {"points": 1, "to": 2, "description": "Weak"},
            {"points": 3, "to": 4, "description": "Fine"},
        ],
    )
    teams = [TeamFactory(league=league, name=n) for n in ("Alpha", "Bravo", "Charlie")]
    submissions = [
        SubmissionFactory(team=t, document=config, submitted_at=timezone.now()) for t in teams
    ]
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    return {
        "tournament": tournament,
        "league": league,
        "config": config,
        "question": question,
        "leveled": leveled,
        "teams": teams,
        "submissions": submissions,
        "user": reviewer.user,
    }


world = module_world(build_world)


def _url(world, page, team):
    return reverse(
        f"documents:review_{page}",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": team.pk,
        },
    )


def _page(client, world, team):
    response = client.get(_url(world, "team", team))
    assert response.status_code == 200
    return response


def test_the_page_carries_the_range_descriptions_the_scoring_aids_need(client, world):
    client.force_login(world["user"])
    html = _page(client, world, world["teams"][0]).content.decode()
    levels = re.search(
        rf'data-question="{world["leveled"].id}"[^>]*data-levels="([^"]*)"', html
    ).group(1)
    assert json.loads(levels.replace("&quot;", '"')) == [
        {"first": 1, "last": 2, "description": "Weak"},
        {"first": 3, "last": 4, "description": "Fine"},
    ]
    assert 'data-levels="[]"' in html  # the plain scale question
    assert "data-score-range" in html and 'aria-live="polite"' in html
    assert "Show all range descriptions" in html
    assert "Hide range descriptions" not in html
    assert 'class="score-legend"' in html
    assert 'data-range="Weak"' in html and "aria-describedby=" in html
