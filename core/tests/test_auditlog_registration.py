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


def test_match_diffs_leave_out_the_version_counter():
    import datetime

    from soccer.tests.factories import MatchFactory

    match = MatchFactory()
    version = match.version
    match.scheduled_start = datetime.datetime(2027, 3, 20, 9, 0, tzinfo=datetime.UTC)
    match.save()
    match.refresh_from_db()
    assert match.version != version  # the counter still moves; it is just not logged
    entry = LogEntry.objects.get_for_object(match).get(action=LogEntry.Action.UPDATE)
    assert "scheduled_start" in entry.changes_dict
    assert "version" not in entry.changes_dict


def test_raw_saves_are_not_audited():
    """Fixture loads (``raw=True``) write no entries, so nothing walks the scope FKs."""
    from django.core import serializers

    from soccer.models import RefereeAvailability
    from soccer.tests.factories import RefereeAvailabilityFactory

    window = RefereeAvailabilityFactory()
    data = serializers.serialize("python", [window])
    pk = window.pk
    window.delete()
    before = LogEntry.objects.count()
    for obj in serializers.deserialize("python", data):
        obj.save()
    assert RefereeAvailability.objects.filter(pk=pk).exists()
    assert LogEntry.objects.count() == before


def test_field_edits_and_league_links_are_audited():
    field = factories.FieldFactory(name="Field 1")
    field.name = "Field 2"
    field.save()
    league = factories.LeagueFactory(tournament=field.tournament)
    field.leagues.add(league)
    field.leagues.remove(league)
    entries = LogEntry.objects.get_for_object(field).order_by("pk")
    assert [entry.action for entry in entries] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
        LogEntry.Action.UPDATE,
        LogEntry.Action.UPDATE,
    ]
    assert entries[1].changes_dict["name"] == ["Field 1", "Field 2"]
    assert entries[2].changes_dict["leagues"] == {
        "type": "m2m",
        "operation": "add",
        "objects": [str(league)],
    }
    assert entries[3].changes_dict["leagues"]["operation"] == "delete"
    assert {entry.additional_data["tournament_id"] for entry in entries} == {field.tournament_id}

    pk = field.pk
    field.delete()
    deletion = LogEntry.objects.get_for_model(type(field)).get(
        object_pk=str(pk), action=LogEntry.Action.DELETE
    )
    assert deletion.additional_data["tournament_id"] == field.tournament_id
