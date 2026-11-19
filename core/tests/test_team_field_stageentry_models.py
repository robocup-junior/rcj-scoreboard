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
    TournamentFactory,
)

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("saved", [True, False])
def test_stageentry_clean_rejects_team_from_another_league(saved):
    build = "create" if saved else "build"
    stage = getattr(StageFactory, build)(league=LeagueFactory())
    team = getattr(TeamFactory, build)(league=LeagueFactory())
    with pytest.raises(ValidationError) as exc:
        StageEntry(stage=stage, team=team).clean()
    assert "team" in exc.value.message_dict


def test_delete_semantics():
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


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("op", ["add", "set"])
def test_cross_tournament_field_league_link_rejected(op, reverse):
    tournament = TournamentFactory()
    field = FieldFactory(tournament=tournament)
    league = LeagueFactory(tournament=tournament)
    if reverse:
        manager, same, foreign = league.fields, field, FieldFactory()
    else:
        manager, same, foreign = field.leagues, league, LeagueFactory()
    with pytest.raises(ValueError), transaction.atomic():
        if op == "add":
            manager.add(foreign)
        else:
            manager.set([same, foreign])
    assert manager.count() == 0


def test_field_full_clean_rejects_links_written_past_the_signal():
    field = FieldFactory()
    Field.leagues.through.objects.create(field=field, league=LeagueFactory())
    with pytest.raises(ValidationError, match="Wrong tournament"):
        field.full_clean()


def test_field_usable_by_is_own_and_shared_fields_of_the_tournament():
    league = LeagueFactory()
    sibling = LeagueFactory(tournament=league.tournament)
    shared, pinned, multi, other = FieldFactory.create_batch(4, tournament=league.tournament)
    pinned.leagues.set([league])
    multi.leagues.set([sibling, league])
    other.leagues.set([sibling])
    FieldFactory()  # shared, but in another tournament
    usable = list(Field.usable_by(league))
    assert sorted(usable, key=lambda f: f.pk) == [shared, pinned, multi]
