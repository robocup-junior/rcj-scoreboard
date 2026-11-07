"""One portal submission per (team, document); a review block stays inside its document's league."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.tests.factories import LeagueFactory, TeamFactory
from documents.models import Submission
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    SubmissionFactory,
    TeamPortalFactory,
)

pytestmark = pytest.mark.django_db


def test_profile_can_hold_one_submission_per_document():
    league = LeagueFactory()
    profile = TeamPortalFactory(team=TeamFactory(league=league))
    doc = DocumentFactory(league=league)
    poster = DocumentFactory(league=league, name="Poster")
    SubmissionFactory(portal=profile, document=doc)
    SubmissionFactory(portal=profile, document=poster)
    with pytest.raises(IntegrityError), transaction.atomic():
        Submission.objects.create(portal=profile, document=doc)


def test_block_config_must_belong_to_its_league():
    block = ReviewBlockFactory(document=DocumentFactory())
    with pytest.raises(ValidationError):
        block.clean()
