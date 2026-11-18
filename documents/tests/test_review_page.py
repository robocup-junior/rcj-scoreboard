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

pytestmark = pytest.mark.django_db

DOC_BLOCKS = [
    {"block_id": "intro", "title": "1. Introduction", "questions": []},
    {"block_id": "robot", "title": "Robot design", "questions": []},
]


@pytest.fixture
def world():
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


def test_page_has_two_panes_divider_and_outline_entry_per_block(client, world):
    html = _get(client, world)
    assert "data-review-panes" in html
    assert 'data-pane="document"' in html and 'data-pane="scores"' in html
    assert re.search(r'data-divider[^>]*role="separator"|role="separator"[^>]*data-divider', html)
    outline = re.search(r"<nav[^>]*data-outline.*?</nav>", html, re.S).group(0)
    assert re.findall(r'href="#block-([^"]+)"', outline) == ["intro", "robot"]
    for block_id in ("intro", "robot"):
        assert f'id="block-{block_id}"' in html
        assert f'data-block-id="{block_id}"' in html


def test_progress_line_reads_12_of_18_scored(client, world):
    Review.objects.create(
        submission=world["submission"],
        reviewer=world["reviewer"].user,
        scores={str(q.id): 3 for q in world["questions"][:12]},
    )
    html = _get(client, world)
    progress = re.search(r"data-review-bar.*?data-review-progress[^>]*>([^<]*)<", html, re.S)
    assert progress.group(1).strip() == "12 of 18 scored"


def test_rubric_blocks_carry_title_for_linking(client, world):
    html = _get(client, world)
    assert 'data-block-title="Robot Design!"' in html
    assert 'data-block-title="1. Introduction"' in html


def test_phone_tabs_and_bar_present(client, world):
    html = _get(client, world)
    tablist = re.search(r'<div[^>]*role="tablist".*?</div>', html, re.S).group(0)
    assert re.findall(r'role="tab"[^>]*>\s*([A-Za-z]+)\s*<', tablist) == ["Document", "Scores"]
    assert "data-review-bar" in html
    assert "data-review-submit" in html


def test_unassigned_reviewer_gets_no_page_at_all(client, world):
    other = ReviewerFactory(league=world["league"])
    ReviewAssignmentFactory(review_block=world["block"], reviewer=other)
    world["reviewer"].block_assignments.all().delete()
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
    assert response.status_code == 403
    assert "data-pane" not in response.content.decode()


def test_submitted_review_page_is_read_only_with_progress_and_no_submit(client, world):
    Review.objects.create(
        submission=world["submission"],
        reviewer=world["reviewer"].user,
        scores={str(q.id): 3 for q in world["questions"][:12]},
        submitted_at=timezone.now(),
    )
    html = _get(client, world)
    assert "data-review-form" not in html and "data-review-submit" not in html
    assert "data-autosave-status" not in html
    assert "<fieldset" in html and " disabled" in html
    assert re.search(r"data-review-progress[^>]*>\s*12 of 18 scored", html)
    assert 'data-pane="document"' in html and "data-divider" in html


def test_archived_tournament_page_is_read_only(client, world):
    tournament = world["tournament"]
    tournament.is_archived = True
    tournament.archived_at = timezone.now()
    tournament.save()
    html = _get(client, world)
    assert "data-review-form" not in html and "data-review-submit" not in html
    assert re.search(r"data-review-progress[^>]*>\s*0 of 18 scored", html)
    assert "data-review-bar" in html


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
