"""StageEntryForm."""

import pytest

from core.forms.tournament import StageEntryForm
from core.models import StageEntry
from core.tests.factories import StageEntryFactory, TeamFactory

pytestmark = pytest.mark.django_db


def _team_choices(form):
    return set(form.fields["team"].queryset.values_list("pk", flat=True))


def test_requires_stage_kwarg():
    with pytest.raises(TypeError, match="requires stage="):
        StageEntryForm()


def test_team_choices_are_unentered_teams_of_the_stage_league(stage):
    free = TeamFactory(league=stage.league)
    StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
    TeamFactory()  # another league
    assert _team_choices(StageEntryForm(stage=stage)) == {free.pk}


def test_save_pins_stage(stage):
    team = TeamFactory(league=stage.league)
    form = StageEntryForm(stage=stage, data={"team": team.pk, "group": "2", "seed": "7"})
    assert form.is_valid(), form.errors
    entry = form.save()
    assert (entry.stage, entry.team, entry.group, entry.seed) == (stage, team, 2, 7)
    assert entry.status == StageEntry.Status.ACTIVE
