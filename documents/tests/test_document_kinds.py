"""One portal submission per (team, document)."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.tests.factories import LeagueFactory, TeamFactory
from documents.models import Submission
from documents.tests.factories import DocumentFactory, SubmissionFactory

pytestmark = pytest.mark.django_db


def test_team_can_hold_one_submission_per_document():
    league = LeagueFactory()
    team = TeamFactory(league=league)
    doc = DocumentFactory(league=league)
    poster = DocumentFactory(league=league, name="Poster")
    SubmissionFactory(team=team, document=doc)
    SubmissionFactory(team=team, document=poster)
    with pytest.raises(IntegrityError), transaction.atomic():
        Submission.objects.create(team=team, document=doc)
