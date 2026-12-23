"""Team, Field (incl. the leagues invariant) and StageEntry models."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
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


def _set_frozen_at(stage, offset_from_entered):
    entry = StageEntryFactory(stage=stage, team=TeamFactory(league=stage.league))
    StageEntry.objects.filter(pk=entry.pk).update(frozen_at=entry.entered_at + offset_from_entered)


def _violations(tournament, league, stage):
    return {
        "team_name_per_league": lambda: TeamFactory.create_batch(2, league=league, name="A"),
        "team_start_number_per_league": lambda: TeamFactory.create_batch(
            2, league=league, start_number=42
        ),
        "field_name_per_tournament": lambda: FieldFactory.create_batch(
            2, tournament=tournament, name="Field 01"
        ),
        "stageentry_stage_team": lambda: StageEntryFactory.create_batch(
            2, stage=stage, team=TeamFactory(league=league)
        ),
        "stageentry_status": lambda: StageEntry.objects.filter(
            pk=StageEntryFactory(stage=stage, team=TeamFactory(league=league)).pk
        ).update(status="garbage"),
        "stageentry_frozen_before_entered": lambda: _set_frozen_at(stage, timedelta(seconds=-1)),
    }


def test_db_constraints_and_uniqueness_scoped_to_the_parent(tournament, league, stage):
    for make in _violations(tournament, league, stage).values():
        with pytest.raises(IntegrityError), transaction.atomic():
            make()

    league = LeagueFactory()
    TeamFactory(league=league, name="a")
    TeamFactory(league=league, name="b")  # NULL start numbers never collide
    for other_league in LeagueFactory.create_batch(2):
        TeamFactory(league=other_league, name="a", start_number=7)
    for tournament in TournamentFactory.create_batch(2):
        FieldFactory(tournament=tournament, name="Field 01")


def test_stageentry_clean_delete_semantics_and_field_league_links():
    for build in ("create", "build"):
        stage = getattr(StageFactory, build)(league=LeagueFactory())
        team = getattr(TeamFactory, build)(league=LeagueFactory())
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
    tournament = TournamentFactory()
    field = FieldFactory(tournament=tournament)
    league = LeagueFactory(tournament=tournament)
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
