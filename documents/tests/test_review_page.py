"""The review page's layout: two panes with a divider, an outline entry per document section,
phone tabs, the progress bar, and rubric sections that carry their title for linking."""

import json
import re

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Document, Review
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

DOC_BLOCKS = [
    {"block_id": "intro", "title": "1. Introduction", "questions": []},
    {"block_id": "robot", "title": "Robot design", "questions": []},
]


def build_world():
    tournament = TournamentFactory()
    league = make_rescue_league(tournament)
    config = DocumentFactory(league=league, name="TDP", requirement="required", blocks=DOC_BLOCKS)
    block = ReviewBlockFactory(document=config, title="Robot Design!")
    questions = [
        ReviewQuestionFactory(review_block=block, scale_least=1, scale_most=6) for _ in range(18)
    ]
    team = TeamFactory(league=league, name="Alpha")
    submission = SubmissionFactory(team=team, document=config, submitted_at=timezone.now())
    reviewer = ReviewerFactory(league=league)
    ReviewAssignmentFactory(review_block=block, reviewer=reviewer)
    return {
        "tournament": tournament,
        "league": league,
        "config": config,
        "block": block,
        "questions": questions,
        "team": team,
        "submission": submission,
        "reviewer": reviewer,
    }


world = module_world(build_world)


def _get(client, world):
    client.force_login(world["reviewer"].user)
    url = reverse(
        "documents:review_team",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": world["team"].pk,
        },
    )
    response = client.get(url)
    assert response.status_code == 200
    return response.content.decode()


def test_the_review_page_has_two_panes_and_goes_read_only_when_submitted_or_archived(client, world):
    html = _get(client, world)
    assert "data-review-panes" in html
    assert 'data-pane="document"' in html and 'data-pane="scores"' in html
    assert re.search(r'data-divider[^>]*role="separator"|role="separator"[^>]*data-divider', html)
    outline = re.search(r"<nav[^>]*data-outline.*?</nav>", html, re.S).group(0)
    assert re.findall(r'href="#block-([^"]+)"', outline) == ["intro", "robot"]
    for block_id in ("intro", "robot"):
        assert f'id="block-{block_id}"' in html
        assert f'data-block-id="{block_id}"' in html
    assert re.search(r"data-review-progress[^>]*>\s*0 of 18 scored", html)

    review = Review.objects.create(
        submission=world["submission"],
        reviewer=world["reviewer"].user,
        scores={str(q.id): 3 for q in world["questions"][:12]},
    )
    html = _get(client, world)
    progress = re.search(r"data-review-bar.*?data-review-progress[^>]*>([^<]*)<", html, re.S)
    assert progress.group(1).strip() == "12 of 18 scored"
    assert "data-review-form" in html and "data-review-submit" in html

    tournament = world["tournament"]
    tournament.is_archived = True
    tournament.archived_at = timezone.now()
    tournament.save()
    html = _get(client, world)
    assert "data-review-form" not in html and "data-review-submit" not in html
    assert re.search(r"data-review-progress[^>]*>\s*12 of 18 scored", html)
    assert "data-review-bar" in html
    tournament.is_archived = False
    tournament.save()

    review.submitted_at = timezone.now()
    review.save()
    html = _get(client, world)
    assert "data-review-form" not in html and "data-review-submit" not in html
    assert "data-autosave-status" not in html
    assert "<fieldset" in html and " disabled" in html
    assert re.search(r"data-review-progress[^>]*>\s*12 of 18 scored", html)
    assert 'data-pane="document"' in html and "data-divider" in html

    other = ReviewerFactory(league=world["league"])
    ReviewAssignmentFactory(review_block=world["block"], reviewer=other)
    world["reviewer"].block_assignments.all().delete()
    url = reverse(
        "documents:review_team",
        kwargs={
            "slug": world["tournament"].slug,
            "abbrev": world["league"].abbrev,
            "pk": world["config"].pk,
            "team_pk": world["team"].pk,
        },
    )
    response = client.get(url)
    assert response.status_code == 403, "an unassigned reviewer gets no page at all"
    assert "data-pane" not in response.content.decode()


def test_review_pages_of_a_document_that_is_not_set_up_create_no_config(client, host, league):
    team = TeamFactory(league=league)
    kwargs = {
        "slug": league.tournament.slug,
        "abbrev": league.abbrev,
        "pk": 999999,
        "team_pk": team.pk,
    }
    # The host is no assigned reviewer: refused (403) before the document is even looked up.
    assert client.get(reverse("documents:review_team", kwargs=kwargs)).status_code in (403, 404)
    body = json.dumps({"kind": "score", "key": "1", "value": 1})
    save = client.post(
        reverse("documents:review_save", kwargs=kwargs), body, content_type="application/json"
    )
    assert save.status_code in (403, 404)
    assert not Document.objects.filter(league=league).exists()
