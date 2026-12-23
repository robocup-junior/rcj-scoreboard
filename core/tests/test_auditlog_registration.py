import pytest
from auditlog.models import LogEntry

from core.tests import factories

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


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

    from core.models import PersonAvailability
    from soccer.tests.factories import PersonAvailabilityFactory

    window = PersonAvailabilityFactory()
    data = serializers.serialize("python", [window])
    pk = window.pk
    window.delete()
    before = LogEntry.objects.count()
    for obj in serializers.deserialize("python", data):
        obj.save()
    assert PersonAvailability.objects.filter(pk=pk).exists()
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


def test_link_entries_list_only_the_members_a_write_really_changes():
    from core.activity.audit import LINKS_EXACT

    field = factories.FieldFactory()
    member, other = (factories.LeagueFactory(tournament=field.tournament) for _ in range(2))
    field.leagues.add(member)

    def links():
        return list(LogEntry.objects.get_for_object(field).order_by("pk"))[2:]

    field.leagues.remove(other)  # not a member: nothing changes, nothing is logged
    field.leagues.clear()  # auditlog would log every league of the site as removed
    field.leagues.clear()  # already empty
    assert [e.changes_dict["leagues"] for e in links()] == [
        {"type": "m2m", "operation": "delete", "objects": [str(member)]}
    ]
    field.leagues.add(member, other)
    field.leagues.remove(member, factories.LeagueFactory(tournament=field.tournament))
    _, added, removed = links()
    assert sorted(added.changes_dict["leagues"]["objects"]) == sorted([str(member), str(other)])
    assert removed.changes_dict["leagues"]["objects"] == [str(member)]
    for entry in links():
        assert entry.additional_data[LINKS_EXACT] is True
        assert entry.additional_data["tournament_id"] == field.tournament_id


def test_link_entries_respect_disabled_auditlog_and_the_flag_is_not_a_marker():
    from auditlog.context import disable_auditlog

    from core.activity.audit import LINKS_EXACT, AuditScopeError, audit_context

    field = factories.FieldFactory()
    league = factories.LeagueFactory(tournament=field.tournament)
    with disable_auditlog():
        field.leagues.add(league)
        field.leagues.clear()
    assert LogEntry.objects.get_for_object(field).count() == 1  # the create
    with pytest.raises(AuditScopeError), audit_context(additional_data={LINKS_EXACT: True}):
        pass
