"""StageEntryForm."""

import re

import pytest

from core.models import StageEntry
from core.tests.factories import StageEntryFactory, TeamFactory
from soccer.stages.forms import StageEntryForm
from tests.facets import run_facets

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def _team_choices(form):
    return set(form.fields["team"].queryset.values_list("pk", flat=True))


def facet_team_choices_are_unentered_teams_of_the_stage_league(stage):
    free = TeamFactory(league=stage.league)
    StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
    TeamFactory()  # another league
    assert _team_choices(StageEntryForm(stage=stage)) == {free.pk}


def facet_save_pins_stage(stage):
    team = TeamFactory(league=stage.league)
    form = StageEntryForm(stage=stage, data={"team": team.pk, "group": "2", "seed": "7"})
    assert form.is_valid(), form.errors
    entry = form.save()
    assert (entry.stage, entry.team, entry.group, entry.seed) == (stage, team, 2, 7)
    assert entry.status == StageEntry.Status.ACTIVE


def facet_team_is_a_single_choice_pick_list_with_the_current_team_checked(stage):
    team = TeamFactory(league=stage.league)
    html = str(StageEntryForm(stage=stage, data={"team": team.pk})["team"])
    assert "data-picklist" in html
    assert re.search(rf'type="radio" name="team" value="{team.pk}"[^>]*checked', html)


def test_the_stage_entry_form_offers_and_saves(stage):
    """One world, many facets, each rolled back (``run_facets``): the world is paid for once."""
    run_facets(
        locals(),
        facet_team_choices_are_unentered_teams_of_the_stage_league,
        facet_save_pins_stage,
        facet_team_is_a_single_choice_pick_list_with_the_current_team_checked,
    )
