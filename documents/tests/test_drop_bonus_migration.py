"""0014 strips the stored maximum / bonus keys from documents."""

import importlib

import pytest
from django.apps import apps

from core.tests.factories import LeagueFactory
from documents.models import Document

pytestmark = pytest.mark.django_db

migration = importlib.import_module("documents.migrations.0014_drop_bonus_points_data")


def test_stored_points_are_stripped_and_counted_per_tournament(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    document = Document.objects.create(
        tournament=tournament,
        league=league,
        name="D",
        scoring={"max_points": 7, "bonus_points": 2, "levels": [0, 1], "unscored": False},
    )
    kept = Document.objects.create(tournament=tournament, league=league, name="K", scoring={})

    changed = migration.strip_points(apps)

    assert changed == {tournament.pk: 1}
    document.refresh_from_db()
    assert document.scoring == {"levels": [0, 1], "unscored": False}
    kept.refresh_from_db()
    assert kept.scoring == {}
