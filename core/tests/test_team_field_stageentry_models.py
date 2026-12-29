"""Team, Field (incl. the leagues invariant) and StageEntry models."""

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import ProtectedError

from core.models import Field, StageEntry, Team
from core.tests.factories import (
    FieldFactory,
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
)

pytestmark = pytest.mark.django_db


def test_stageentry_clean_delete_semantics_and_field_league_links(tournament, league):
    other = LeagueFactory(tournament=tournament)
    for build in ("create", "build"):
        stage = getattr(StageFactory, build)(league=league)
        team = getattr(TeamFactory, build)(league=other)
        with pytest.raises(ValidationError) as exc:
            StageEntry(stage=stage, team=team).clean()
        assert "team" in exc.value.message_dict, build

    entry = StageEntryFactory()
    with pytest.raises(ProtectedError):
        entry.team.delete()
    entry.stage.delete()
    assert not StageEntry.objects.filter(pk=entry.pk).exists()
    assert Team.objects.filter(pk=entry.team.pk).exists()
    entry.team.league.delete()
    assert not Team.objects.filter(pk=entry.team.pk).exists()
    field = FieldFactory()
    field.tournament.delete()
    assert not Field.objects.filter(pk=field.pk).exists()

    # A field and a league of different tournaments cannot be linked, either way round.
    field = FieldFactory(tournament=tournament)
    foreign_field, foreign_league = FieldFactory(), LeagueFactory()
    for op in ("add", "set"):
        for reverse in (False, True):
            if reverse:
                manager, same, foreign = league.fields, field, foreign_field
            else:
                manager, same, foreign = field.leagues, league, foreign_league
            with pytest.raises(ValueError), transaction.atomic():
                if op == "add":
                    manager.add(foreign)
                else:
                    manager.set([same, foreign])
            assert manager.count() == 0, (op, reverse)
    # A link written past the signal is caught by full_clean.
    Field.leagues.through.objects.create(field=field, league=foreign_league)
    with pytest.raises(ValidationError, match="Wrong tournament"):
        field.full_clean()
