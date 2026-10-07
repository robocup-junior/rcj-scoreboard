import datetime

import pytest
from auditlog.models import LogEntry
from django.utils import timezone

from core.tests import factories
from soccer.models import MatchCapabilityToken
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, VenueAvailabilityFactory

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "factory",
    [
        factories.TournamentFactory,
        factories.LeagueFactory,
        factories.StageFactory,
        factories.TeamFactory,
    ],
)
def test_create_update_and_delete_are_audited(factory):
    obj = factory(name="Original")
    obj.name = "Renamed"
    obj.save()
    entries = LogEntry.objects.get_for_object(obj)
    assert [entry.action for entry in entries.order_by("pk")] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
    ]
    assert "name" in entries.get(action=LogEntry.Action.UPDATE).changes_dict

    pk = obj.pk
    obj.delete()
    deletions = LogEntry.objects.get_for_model(type(obj)).filter(object_pk=str(pk))
    assert deletions.filter(action=LogEntry.Action.DELETE).exists()


def test_venue_edits_and_league_links_are_audited():
    venue = factories.VenueFactory(name="Field 1")
    venue.name = "Field 2"
    venue.save()
    league = factories.LeagueFactory(tournament=venue.tournament)
    venue.leagues.add(league)
    entries = LogEntry.objects.get_for_object(venue).order_by("pk")
    assert [entry.action for entry in entries] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
        LogEntry.Action.UPDATE,
    ]
    assert entries[1].changes_dict["name"] == ["Field 1", "Field 2"]
    assert entries[2].changes_dict["leagues"]["objects"] == [str(league)]

    pk = venue.pk
    venue.delete()
    deletions = LogEntry.objects.get_for_model(type(venue)).filter(object_pk=str(pk))
    assert deletions.filter(action=LogEntry.Action.DELETE).exists()


@pytest.mark.parametrize(
    "factory, field, value",
    [
        (factories.TournamentMembershipFactory, "role", "editor"),
        (SoccerStageConfigFactory, "num_qualifiers", 2),
        (VenueAvailabilityFactory, "ends_at", datetime.time(13, 0)),
    ],
)
def test_tournament_config_models_are_audited(factory, field, value):
    obj = factory()
    setattr(obj, field, value)
    obj.save()
    entries = LogEntry.objects.get_for_object(obj).order_by("pk")
    assert [entry.action for entry in entries] == [LogEntry.Action.CREATE, LogEntry.Action.UPDATE]
    assert field in entries[1].changes_dict


def test_token_entries_never_hold_its_selector_or_secret_hash():
    token, raw = MatchCapabilityToken.mint(
        match=MatchFactory(), created_by=factories.UserFactory(), ttl=datetime.timedelta(hours=1)
    )
    token.consumed_at = timezone.now()
    token.save(update_fields=["consumed_at"])
    entries = LogEntry.objects.get_for_object(token).order_by("pk")
    assert [entry.action for entry in entries] == [LogEntry.Action.CREATE, LogEntry.Action.UPDATE]
    assert "created_by" in entries[0].changes_dict
    assert list(entries[1].changes_dict) == ["consumed_at"]
    for entry in entries:
        assert {"selector", "verifier_hash"}.isdisjoint(entry.changes_dict)
        logged = str(entry.changes_dict)
        for secret in (token.selector, token.verifier_hash, raw.split(".")[1]):
            assert secret not in logged
