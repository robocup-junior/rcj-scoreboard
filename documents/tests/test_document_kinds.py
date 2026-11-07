"""One config per (league, material kind): helpers, uniqueness, and Rescue scoring parity."""

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction

from core.tests.factories import LeagueFactory, TeamFactory
from documents.models import (
    Document,
    Submission,
    document_config_for,
    get_or_create_document_config,
)
from documents.review import compute_document_scores, compute_material_scores
from documents.tests.factories import (
    DocumentFactory,
    ReviewBlockFactory,
    ReviewQuestionFactory,
    SubmissionFactory,
    TeamPortalFactory,
)

pytestmark = pytest.mark.django_db


def test_new_config_defaults_keep_rescue_behaviour():
    config = get_or_create_document_config(LeagueFactory())
    assert config.kind == "document" and not config.enabled
    assert config.late_policy == "closed" and config.score_mode == "normalized"
    assert not config.counts_toward_ranking


def test_one_config_per_league_and_kind():
    league = LeagueFactory()
    get_or_create_document_config(league)
    tdp = get_or_create_document_config(league, kind="tdp")
    assert document_config_for(league, "tdp") == tdp
    assert document_config_for(league, "poster") is None
    with pytest.raises(IntegrityError), transaction.atomic():
        Document.objects.create(tournament=league.tournament, league=league, kind="tdp")


def test_profile_can_hold_one_document_per_config():
    league = LeagueFactory()
    profile = TeamPortalFactory(team=TeamFactory(league=league))
    doc = get_or_create_document_config(league)
    poster = get_or_create_document_config(league, kind="poster")
    SubmissionFactory(portal=profile, document=doc)
    SubmissionFactory(portal=profile, document=poster)
    with pytest.raises(IntegrityError), transaction.atomic():
        Submission.objects.create(portal=profile, document=doc)


def test_block_config_must_belong_to_its_league():
    block = ReviewBlockFactory(document=DocumentFactory())
    with pytest.raises(ValidationError):
        block.clean()


def test_material_scores_equal_document_scores():
    league = LeagueFactory()
    team = TeamFactory(league=league)
    config = DocumentFactory(league=league)
    block = ReviewBlockFactory(league=league, document=config)
    ReviewQuestionFactory(review_block=block)
    assert compute_material_scores(config) == compute_document_scores(league)
    assert compute_document_scores(league)[team.id]["score"] == 0
