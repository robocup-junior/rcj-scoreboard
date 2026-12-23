"""Previous/next team, "Submit and next team" and the scoring aids the review page emits."""

import json
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Review
from documents.tests.factories import (
    DocumentFactory,
    ReviewAssignmentFactory,
    ReviewBlockFactory,
    ReviewerFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    post_review_submit,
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


def _submit(client, world, team):
    submission = next(s for s in world["submissions"] if s.team_id == team.pk)
    Review.objects.update_or_create(
        submission=submission,
        reviewer=world["user"],
        defaults={"scores": {str(world["question"].id): 4}},
    )
    return post_review_submit(client, _url(world, "submit", team), submission)


@pytest.mark.sweep
def test_prev_next_follow_my_reviews_order_and_submit_and_next_finds_the_unfinished_team(
    client, world
):
    client.force_login(world["user"])
    a, b, c = world["teams"]
    response = _page(client, world, b)
    assert response.context["prev_url"] == _url(world, "team", a)
    assert response.context["next_url"] == _url(world, "team", c)
    html = response.content.decode()
    assert "Previous team" in html and "Next team" in html
    first = _page(client, world, a)
    assert first.context["prev_url"] is None
    assert re.search(r"<button[^>]*disabled[^>]*>Previous team", first.content.decode())
    assert _page(client, world, c).context["next_url"] is None

    assert "Submit and next team" in first.content.decode()
    missing = post_review_submit(client, _url(world, "submit", a), world["submissions"][0])
    assert missing.status_code == 400
    assert missing.json()["missing"] == [
        {
            "question_id": str(world["question"].id),
            "title": world["question"].title,
            "block_title": world["question"].review_block.title,
        }
    ]
    assert _submit(client, world, b).json()["next_url"] == _url(world, "team", c)
    # C is the last one, so it wraps to the earlier unfinished team A.
    assert _submit(client, world, c).json()["next_url"] == _url(world, "team", a)
    assert "Submit and next team" not in _page(client, world, a).content.decode()
    # Nothing unfinished remains: the My reviews page.
    last = _submit(client, world, a).json()["next_url"]
    assert last == reverse("documents:my_reviews", kwargs={"slug": world["tournament"].slug})


@pytest.mark.sweep
def test_declared_conflict_team_is_absent_from_prev_next_and_submit_next(client, world):
    client.force_login(world["user"])
    a, _b, c = world["teams"]
    Review.objects.create(
        submission=world["submissions"][1],
        reviewer=world["user"],
        conflict_declared_at=timezone.now(),
    )
    page = _page(client, world, a)
    assert page.context["next_url"] == _url(world, "team", c)
    assert page.context["next_unfinished_url"] == _url(world, "team", c)
    assert _page(client, world, c).context["prev_url"] == _url(world, "team", a)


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
