"""Tests for StageEntryForm (issue #14)."""

import pytest

from core.forms.tournament import StageEntryForm
from core.models import StageEntry
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)

pytestmark = pytest.mark.django_db


def test_form_requires_stage_kwarg():
    with pytest.raises(TypeError, match="requires stage="):
        StageEntryForm()


def test_form_team_queryset_is_scoped_to_stage_league():
    league_a = LeagueFactory()
    league_b = LeagueFactory()
    team_in = TeamFactory(league=league_a, name="InScope")
    team_out = TeamFactory(league=league_b, name="OutOfScope")
    stage = StageFactory(league=league_a)

    form = StageEntryForm(stage=stage)
    choices = set(form.fields["team"].queryset.values_list("pk", flat=True))
    assert team_in.pk in choices
    assert team_out.pk not in choices


def test_form_excludes_already_entered_teams_on_create():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    t1 = TeamFactory(league=league, name="Entered")
    t2 = TeamFactory(league=league, name="NotEntered")
    StageEntryFactory(stage=stage, team=t1)

    form = StageEntryForm(stage=stage)
    choices = set(form.fields["team"].queryset.values_list("pk", flat=True))
    assert t1.pk not in choices
    assert t2.pk in choices


def test_form_on_update_drops_team_field():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    entry = StageEntryFactory(stage=stage, team=team)

    form = StageEntryForm(instance=entry, stage=stage)
    assert "team" not in form.fields
    # group and seed remain editable
    assert "group" in form.fields
    assert "seed" in form.fields


def test_form_save_pins_stage_and_creates_entry():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)

    form = StageEntryForm(stage=stage, data={"team": team.pk, "group": "", "seed": ""})
    assert form.is_valid(), form.errors
    entry = form.save()
    assert entry.stage_id == stage.pk
    assert entry.team_id == team.pk
    assert entry.status == StageEntry.Status.ACTIVE


def test_form_rejects_duplicate_stage_team_pair():
    """Second entry for the same (stage, team) must surface as a form
    error, not an IntegrityError at save time."""
    league = LeagueFactory()
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)
    StageEntryFactory(stage=stage, team=team)

    form = StageEntryForm(stage=stage, data={"team": team.pk, "group": "", "seed": ""})
    assert not form.is_valid()
    # The excluded-team queryset narrowing makes this a "not in
    # choices" error on the team field, not a unique-constraint error
    # on __all__. Either shape is acceptable; the key property is
    # that validation FAILED before save.
    assert form.errors  # any error is fine


def test_form_accepts_optional_group_and_seed():
    league = LeagueFactory()
    stage = StageFactory(league=league)
    team = TeamFactory(league=league)

    form = StageEntryForm(stage=stage, data={"team": team.pk, "group": "2", "seed": "7"})
    assert form.is_valid(), form.errors
    entry = form.save()
    assert entry.group == 2
    assert entry.seed == 7
