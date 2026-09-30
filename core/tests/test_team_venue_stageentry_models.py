"""Team, Venue (incl. the leagues invariant) and StageEntry models."""

from datetime import timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models import ProtectedError

from core.models import StageEntry, Team, Venue
from core.tests.factories import (
    LeagueFactory,
    StageEntryFactory,
    StageFactory,
    TeamFactory,
    TournamentFactory,
    VenueFactory,
)

pytestmark = pytest.mark.django_db


def test_team_defaults_and_str():
    team = TeamFactory(name="Robonauts")
    team.refresh_from_db()
    assert str(team) == "Robonauts"
    assert (team.mentor_name, team.mentor_email, team.members) == ("", "", "")
    assert (team.seed, team.start_number) == (None, None)
    assert team.external_ref == {}


def test_stageentry_defaults():
    entry = StageEntryFactory()
    assert entry.status == StageEntry.Status.ACTIVE
    assert entry.frozen_at is None


def _set_frozen_at(offset_from_entered):
    entry = StageEntryFactory()
    StageEntry.objects.filter(pk=entry.pk).update(frozen_at=entry.entered_at + offset_from_entered)


VIOLATIONS = {
    "team_name_per_league": lambda: TeamFactory.create_batch(2, league=LeagueFactory(), name="A"),
    "team_start_number_per_league": lambda: TeamFactory.create_batch(
        2, league=LeagueFactory(), start_number=42
    ),
    "venue_name_per_tournament": lambda: VenueFactory.create_batch(
        2, tournament=TournamentFactory(), name="Field 01"
    ),
    "stageentry_stage_team": lambda: StageEntryFactory.create_batch(
        2, stage=StageFactory(), team=TeamFactory()
    ),
    "stageentry_status": lambda: StageEntry.objects.filter(pk=StageEntryFactory().pk).update(
        status="garbage"
    ),
    "stageentry_frozen_before_entered": lambda: _set_frozen_at(timedelta(seconds=-1)),
}


@pytest.mark.parametrize("violation", VIOLATIONS)
def test_db_constraints(violation):
    with pytest.raises(IntegrityError):
        VIOLATIONS[violation]()


def test_uniqueness_is_scoped_to_parent():
    league = LeagueFactory()
    TeamFactory(league=league, name="a")
    TeamFactory(league=league, name="b")  # NULL start numbers never collide
    for other_league in LeagueFactory.create_batch(2):
        TeamFactory(league=other_league, name="a", start_number=7)
    for tournament in TournamentFactory.create_batch(2):
        VenueFactory(tournament=tournament, name="Field 01")


@pytest.mark.parametrize("offset", [timedelta(0), timedelta(seconds=1)])
def test_frozen_at_may_equal_or_follow_entered_at(offset):
    _set_frozen_at(offset)


@pytest.mark.parametrize("saved", [True, False])
def test_stageentry_clean_rejects_team_from_another_league(saved):
    build = "create" if saved else "build"
    stage = getattr(StageFactory, build)(league=LeagueFactory())
    team = getattr(TeamFactory, build)(league=LeagueFactory())
    with pytest.raises(ValidationError) as exc:
        StageEntry(stage=stage, team=team).clean()
    assert "team" in exc.value.message_dict


def test_stageentry_clean_accepts_team_from_the_stage_league():
    stage = StageFactory()
    StageEntry(stage=stage, team=TeamFactory(league=stage.league)).full_clean()


def test_stageentry_ordering_is_group_then_seed():
    stage = StageFactory()
    second = StageEntryFactory(stage=stage, group=1, seed=2)
    third = StageEntryFactory(stage=stage, group=2, seed=1)
    first = StageEntryFactory(stage=stage, group=1, seed=1)
    assert list(StageEntry.objects.filter(stage=stage)) == [first, second, third]


def test_delete_semantics():
    entry = StageEntryFactory()
    with pytest.raises(ProtectedError):
        entry.team.delete()
    entry.stage.delete()
    assert not StageEntry.objects.filter(pk=entry.pk).exists()
    assert Team.objects.filter(pk=entry.team.pk).exists()

    entry.team.league.delete()
    assert not Team.objects.filter(pk=entry.team.pk).exists()

    venue = VenueFactory()
    venue.tournament.delete()
    assert not Venue.objects.filter(pk=venue.pk).exists()


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("op", ["add", "set"])
def test_cross_tournament_venue_league_link_rejected(op, reverse):
    tournament = TournamentFactory()
    venue = VenueFactory(tournament=tournament)
    league = LeagueFactory(tournament=tournament)
    if reverse:
        manager, same, foreign = league.venues, venue, VenueFactory()
    else:
        manager, same, foreign = venue.leagues, league, LeagueFactory()
    with pytest.raises(ValueError), transaction.atomic():
        if op == "add":
            manager.add(foreign)
        else:
            manager.set([same, foreign])
    assert manager.count() == 0


def test_same_tournament_venue_league_link_allowed():
    venue = VenueFactory()
    league = LeagueFactory(tournament=venue.tournament)
    venue.leagues.add(league)
    assert list(venue.leagues.all()) == [league]


def test_venue_full_clean_rejects_links_written_past_the_signal():
    venue = VenueFactory()
    Venue.leagues.through.objects.create(venue=venue, league=LeagueFactory())
    with pytest.raises(ValidationError, match="Wrong tournament"):
        venue.full_clean()


def test_venue_usable_by_and_allows_agree():
    league = LeagueFactory()
    sibling = LeagueFactory(tournament=league.tournament)
    universal, pinned, shared, other = VenueFactory.create_batch(4, tournament=league.tournament)
    pinned.leagues.set([league])
    shared.leagues.set([league, sibling])
    other.leagues.set([sibling])
    usable = set(Venue.objects.filter(Venue.usable_by(league)))
    assert usable == {universal, pinned, shared}
    prefetched = Venue.objects.prefetch_related("leagues")
    assert {v for v in prefetched if v.allows(league.pk)} == usable
