import pytest
from auditlog.models import LogEntry

from core.tests import factories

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
