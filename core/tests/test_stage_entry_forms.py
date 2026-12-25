"""StageEntryForm."""

import pytest

from core.tests.factories import StageEntryFactory, TeamFactory
from soccer.stages.forms import StageEntryForm
from tests.facets import scenario

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _team_choices(form):
    return set(form.fields["team"].queryset.values_list("pk", flat=True))


def facet_team_choices_are_unentered_teams_of_the_stage_league(stage):
    free = TeamFactory(league=stage.league)
    StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
    TeamFactory()  # another league
    assert _team_choices(StageEntryForm(stage=stage)) == {free.pk}


test_the_stage_entry_form_offers_and_saves = scenario("stage")
