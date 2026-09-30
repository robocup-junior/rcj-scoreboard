"""django-auditlog coverage of the referee models, with host-only free text redacted."""

import pytest
from auditlog.models import LogEntry
from auditlog.registry import auditlog

from soccer.models import (
    MatchReferee,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
)
from soccer.tests.factories import (
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
)

pytestmark = pytest.mark.django_db


def test_referee_models_are_audited():
    registered = auditlog.get_models()
    for model in (
        Referee,
        MatchReferee,
        RefereeAvailability,
        RefereeLeagueEligibility,
        RefereeTeamConflict,
    ):
        assert model in registered


def test_match_referee_create_update_and_delete_are_audited():
    assignment = MatchRefereeFactory()
    assignment.role = MatchReferee.Role.ASSISTANT
    assignment.save()
    pk = assignment.pk
    assignment.delete()

    entries = LogEntry.objects.get_for_model(MatchReferee).filter(object_pk=str(pk))
    assert [entry.action for entry in entries.order_by("pk")] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
        LogEntry.Action.DELETE,
    ]
    assert entries.get(action=LogEntry.Action.UPDATE).changes_dict["role"] == [
        "main",
        "assistant",
    ]


@pytest.mark.parametrize(
    "factory, field",
    [(RefereeTeamConflictFactory, "reason"), (RefereeFactory, "notes")],
)
def test_host_only_free_text_is_redacted_in_the_log(factory, field):
    obj = factory(**{field: "Sibling of the goalkeeper"})
    setattr(obj, field, "Coached this team last season")
    obj.save()
    pk = obj.pk
    obj.delete()

    entries = LogEntry.objects.get_for_model(type(obj)).filter(object_pk=str(pk)).order_by("pk")
    assert [entry.action for entry in entries] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
        LogEntry.Action.DELETE,
    ]
    # The edit still shows up as a change; the text itself never reaches the log.
    assert entries[1].changes_dict[field] == ["[redacted]", "[redacted]"]
    for entry in entries:
        assert "goalkeeper" not in str(entry.changes)
        assert "season" not in str(entry.changes)
        assert "goalkeeper" not in entry.object_repr


@pytest.mark.parametrize(
    "factory, field",
    [(RefereeTeamConflictFactory, "reason"), (RefereeFactory, "notes")],
)
def test_redaction_keeps_blank_values_visible(factory, field):
    obj = factory(**{field: ""})
    setattr(obj, field, "Sibling of the goalkeeper")
    obj.save()
    setattr(obj, field, "")
    obj.save()

    entries = LogEntry.objects.get_for_model(type(obj)).filter(object_pk=str(obj.pk)).order_by("pk")
    assert [entry.changes_dict[field] for entry in entries] == [
        ["None", ""],
        ["", "[redacted]"],
        ["[redacted]", ""],
    ]
