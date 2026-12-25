"""A scale answer of 0 is an answer: shown as 0, never as the "—" of a missing one."""

import re

import pytest
from django.template.loader import render_to_string
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Document, Submission
from documents.tests.factories import DocumentFactory, team_contact, team_document_url
from tests.helpers import change

pytestmark = pytest.mark.django_db

BLOCKS = [
    {
        "block_id": "b1",
        "title": "Scales",
        "questions": [
            {
                "question_id": "q_scale",
                "type": "scale",
                "title": "Confidence",
                "scale": {"least": 0, "most": 5},
            }
        ],
    }
]


@pytest.mark.sweep
@pytest.mark.parametrize(("answer", "shown"), [(0, "0"), (3, "3"), (None, "—"), ("", "—")])
def test_reviewer_blocks_show_zero_and_dash_only_for_missing(answer, shown):
    blocks = [
        {
            "block_id": "b1",
            "title": "Scales",
            "questions": [
                {"question_id": "q", "type": "scale", "title": "Confidence", "answer": answer}
            ],
        }
    ]

    html = render_to_string("documents/_review_submission_blocks.html", {"blocks": blocks})

    assert re.search(rf"<div>{shown}</div>", html)


def test_read_only_portal_page_shows_a_zero_answer(client):
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=make_rescue_league(tournament), name="Alpha")
    DocumentFactory(league=team.league, name="TDP", blocks=BLOCKS, requirement="required")
    client.force_login(team_contact(team))
    config = Document.objects.get(league=team.league)
    Submission.objects.create(
        team=team, document=config, answers={"q_scale": 0}, submitted_at=timezone.now()
    )
    change(tournament, is_archived=True, archived_at=timezone.now())

    html = client.get(team_document_url(tournament, team)).content.decode()

    assert "Read-only." in html
    assert re.search(r"<div>0</div>", html)
