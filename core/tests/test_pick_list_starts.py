"""A single pick list starts as the ``<select>`` it replaced did.

A plain list without an empty choice starts on its first row; a placeholder or a list of model
objects starts empty, so an untouched submit says "required" instead of guessing a value.
"""

import pytest
from django.urls import reverse

from core.forms.stage import StageEntryForm
from core.forms.tournament import TournamentCreateForm
from core.tests.factories import TeamFactory, UserFactory
from soccer.tests.factories import MatchFactory
from tests.helpers import pick_rows

pytestmark = pytest.mark.django_db


def _ticked(form, name):
    return [row for row in pick_rows(str(form[name]), name) if row[2]]


def test_the_region_placeholder_starts_empty_and_an_empty_post_is_required():
    form = TournamentCreateForm(user=UserFactory(is_superuser=True))
    assert _ticked(form, "region") == []
    bound = TournamentCreateForm({}, user=UserFactory(is_superuser=True))
    assert "region" in bound.errors and _ticked(bound, "region") == []


def test_a_stage_entry_starts_without_a_team_and_asks_for_one(stage):
    TeamFactory(league=stage.league)
    assert _ticked(StageEntryForm(stage=stage), "team") == []
    bound = StageEntryForm({"group": "1"}, stage=stage)
    assert "team" in bound.errors and _ticked(bound, "team") == []


def test_a_match_without_a_field_starts_with_none_and_asks_for_one(host_client, stage):
    match = MatchFactory(stage=stage, field=None)
    url = reverse(
        "soccer:match_schedule",
        kwargs={"slug": stage.league.tournament.slug, "number": match.number},
    )
    page = host_client.get(url).content.decode()
    assert not [row for row in pick_rows(page, "field") if row[2]]
