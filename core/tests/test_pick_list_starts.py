"""A single pick list starts as the ``<select>`` it replaced did.

A plain list without an empty choice starts on its first row; a placeholder or a list of model
objects starts empty, so an untouched submit says "required" instead of guessing a value.
"""

import pytest

from core.forms.tournament import TournamentCreateForm
from core.tests.factories import TeamFactory, UserFactory
from soccer.stages.forms import StageEntryForm
from tests.helpers import pick_rows

pytestmark = pytest.mark.django_db


def _ticked(form, name):
    return [row for row in pick_rows(str(form[name]), name) if row[2]]


def test_a_placeholder_or_a_list_of_model_objects_starts_empty_and_asks(stage):
    # The region placeholder starts empty, and an empty post is required.
    form = TournamentCreateForm(user=UserFactory(is_superuser=True))
    assert _ticked(form, "region") == []
    bound = TournamentCreateForm({}, user=UserFactory(is_superuser=True))
    assert "region" in bound.errors and _ticked(bound, "region") == []
    # A stage entry starts without a team and asks for one.
    TeamFactory(league=stage.league)
    assert _ticked(StageEntryForm(stage=stage), "team") == []
    bound = StageEntryForm({"group": "1"}, stage=stage)
    assert "team" in bound.errors and _ticked(bound, "team") == []
