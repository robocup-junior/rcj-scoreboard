import pytest
from auditlog.models import LogEntry

from core.tests import factories
from tests.helpers import change

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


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
    # The field's own edit and its deletion are logged and stamped as well.
    old, pk = field.name, field.pk
    change(field, name="Field 77")
    edited = LogEntry.objects.get_for_object(field).latest("pk")
    assert edited.changes_dict["name"] == [old, "Field 77"]
    field.delete()
    deleted = LogEntry.objects.get_for_model(type(field)).get(
        object_pk=str(pk), action=LogEntry.Action.DELETE
    )
    for entry in (edited, deleted):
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
