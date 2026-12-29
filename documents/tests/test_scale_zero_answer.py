"""A scale answer of 0 is an answer: shown as 0, never as the "—" of a missing one."""

import re

import pytest
from django.utils import timezone

from core.tests.factories import TeamFactory, TournamentFactory, make_rescue_league
from documents.models import Document, Submission
from documents.tests.factories import DocumentFactory, team_contact, team_document_url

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


def test_read_only_portal_page_shows_a_zero_answer(client):
    tournament = TournamentFactory(is_public=False)
    team = TeamFactory(league=make_rescue_league(tournament), name="Alpha")
    DocumentFactory(league=team.league, name="TDP", blocks=BLOCKS, requirement="required")
    client.force_login(team_contact(team))
    config = Document.objects.get(league=team.league)
    Submission.objects.create(
        team=team, document=config, answers={"q_scale": 0}, submitted_at=timezone.now()
    )
    tournament.is_archived = True
    tournament.archived_at = timezone.now()
    tournament.save()

    html = client.get(team_document_url(tournament, team)).content.decode()

    assert "Read-only." in html
    assert re.search(r"<div>0</div>", html)
