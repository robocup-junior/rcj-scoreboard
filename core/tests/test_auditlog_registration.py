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
