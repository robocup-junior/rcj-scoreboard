"""0014 strips the stored maximum / bonus keys and the templates' bonus flags."""

import importlib

import pytest
from django.apps import apps

from core.tests.factories import LeagueFactory
from documents.models import Document, DocumentType
from documents.tests.factories import tournament_type

pytestmark = pytest.mark.django_db

migration = importlib.import_module("documents.migrations.0014_drop_bonus_points_data")


def test_stored_points_and_bonus_flags_are_stripped_and_counted_per_tournament(tournament):
    template = tournament_type(tournament, "tdp")  # first: it re-runs the strip over every row
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    document = Document.objects.create(
        tournament=tournament,
        league=league,
        name="D",
        scoring={"max_points": 7, "bonus_points": 2, "levels": [0, 1], "unscored": False},
    )
    kept = Document.objects.create(tournament=tournament, league=league, name="K", scoring={})
    template.scoring = {"max_points": 7, "bonus_points": 2, "levels": [0, 1, 3, 5]}
    template.rubric[0]["questions"][-1]["bonus"] = True
    template.save()

    changed = migration.strip_points(apps)

    assert changed == {tournament.pk: 2}  # the document and the tournament's template
    document.refresh_from_db()
    assert document.scoring == {"levels": [0, 1], "unscored": False}
    assert kept.scoring == {}
    template = DocumentType.objects.get(pk=template.pk)
    assert template.scoring == {"levels": [0, 1, 3, 5]}
    assert not any("bonus" in q for b in template.rubric for q in b["questions"])
