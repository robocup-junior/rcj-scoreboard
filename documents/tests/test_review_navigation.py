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

pytestmark = pytest.mark.django_db


@pytest.fixture
def world():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    config = DocumentFactory(league=league, name="TDP", requirement="required")
    block = ReviewBlockFactory(league=league, document=config)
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


def test_prev_next_follow_my_reviews_order(client, world):
    client.force_login(world["user"])
    a, b, c = world["teams"]
    response = _page(client, world, b)
    assert response.context["prev_url"] == _url(world, "team", a)
    assert response.context["next_url"] == _url(world, "team", c)
    html = response.content.decode()
    assert "Previous team" in html and "Next team" in html


def test_prev_next_none_at_ends(client, world):
    client.force_login(world["user"])
    a, _b, c = world["teams"]
    first = _page(client, world, a)
    assert first.context["prev_url"] is None
    assert re.search(r"<button[^>]*disabled[^>]*>Previous team", first.content.decode())
    assert _page(client, world, c).context["next_url"] is None


def test_submit_and_next_skips_submitted_teams(client, world):
    client.force_login(world["user"])
    a, b, c = world["teams"]
    assert _submit(client, world, a).status_code == 200
    # B's review is submitted: C is the next unfinished team.
    response = _submit(client, world, b)
    assert response.json()["next_url"] == _url(world, "team", c)
    # C is the last one: nothing unfinished remains, so the My reviews page.
    last = _submit(client, world, c).json()["next_url"]
    assert last == reverse("documents:my_reviews", kwargs={"slug": world["tournament"].slug})


def test_submit_and_next_button_only_while_an_unfinished_team_remains(client, world):
    client.force_login(world["user"])
    a, b, c = world["teams"]
    assert "Submit and next team" in _page(client, world, a).content.decode()
    _submit(client, world, b)
    _submit(client, world, c)
    assert "Submit and next team" not in _page(client, world, a).content.decode()


def test_submit_missing_returns_400_list(client, world):
    client.force_login(world["user"])
    response = post_review_submit(
        client, _url(world, "submit", world["teams"][0]), world["submissions"][0]
    )
    assert response.status_code == 400
    assert response.json()["missing"] == [
        {
            "question_id": str(world["question"].id),
            "title": world["question"].title,
            "block_title": world["question"].review_block.title,
        }
    ]


def test_chosen_range_description_in_page_data(client, world):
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


def test_range_switch_label_and_legend_list_present(client, world):
    client.force_login(world["user"])
    html = _page(client, world, world["teams"][0]).content.decode()
    assert "Show all range descriptions" in html
    assert "Hide range descriptions" not in html
    assert 'class="score-legend"' in html
    assert 'data-range="Weak"' in html and "aria-describedby=" in html


def test_submit_and_next_wraps_to_an_earlier_unfinished_team(client, world):
    client.force_login(world["user"])
    a, b, c = world["teams"]
    _submit(client, world, b)
    assert _submit(client, world, c).json()["next_url"] == _url(world, "team", a)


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
