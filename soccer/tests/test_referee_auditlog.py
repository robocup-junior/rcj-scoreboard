"""django-auditlog coverage of the referee models, with host-only free text redacted."""

import csv
import io

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile

from core.tests.factories import PersonFactory, TeamFactory
from soccer.models import (
    MatchReferee,
    RefereeTeamConflict,
)
from soccer.tests.audit_helpers import log_entries
from soccer.tests.factories import (
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
)
from tests.facets import scenario
from tests.helpers import change, url

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

# A referee's notes are its person's now; the person masks them in the log.
FREE_TEXT = [(RefereeTeamConflictFactory, "reason"), (PersonFactory, "notes")]
SECRET = "Sibling of the goalkeeper"


def facet_match_referee_create_update_and_delete_are_audited():
    assignment = MatchRefereeFactory()
    tournament_id = assignment.match.stage.league.tournament_id
    change(assignment, role=MatchReferee.Role.ASSISTANT)
    pk = assignment.pk
    assignment.delete()

    entries = log_entries(assignment, pk=pk)
    assert [entry.action for entry in entries] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
        LogEntry.Action.DELETE,
    ]
    assert entries.get(action=LogEntry.Action.UPDATE).changes_dict["role"] == [
        "main",
        "assistant",
    ]
    assert {entry.additional_data["tournament_id"] for entry in entries} == {tournament_id}


@pytest.mark.parametrize(("factory", "field"), FREE_TEXT)
def facet_host_only_free_text_is_redacted_in_the_log(factory, field):
    obj = factory(**{field: SECRET})
    setattr(obj, field, "Coached this team last season")
    obj.save()
    pk = obj.pk
    obj.delete()

    entries = log_entries(obj, pk=pk)
    assert [entry.action for entry in entries] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
        LogEntry.Action.DELETE,
    ]
    # The edit still shows up as a change; the text itself never reaches the log.
    assert [entry.changes_dict[field] for entry in entries] == [
        ["None", "[redacted]"],
        ["[redacted]", "[redacted]"],
        ["[redacted]", "None"],
    ]
    for entry in entries:
        assert "goalkeeper" not in str(entry.changes)
        assert "season" not in str(entry.changes)
        assert "goalkeeper" not in entry.object_repr


@pytest.mark.parametrize(("factory", "field"), FREE_TEXT)
def facet_redaction_keeps_blank_values_visible(factory, field):
    obj = factory(**{field: ""})
    setattr(obj, field, SECRET)
    obj.save()
    setattr(obj, field, "")
    obj.save()

    assert [entry.changes_dict[field] for entry in log_entries(obj)] == [
        ["None", ""],
        ["", "[redacted]"],
        ["[redacted]", ""],
    ]


def _activity(client, tournament):
    page = client.get(url("activity", tournament))
    response = client.get(url("activity_csv", tournament))
    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))
    return page.content.decode(), rows


def facet_activity_page_and_csv_show_redacted_text(host_client, tournament):
    LogEntry.objects.all().delete()
    referee = RefereeFactory(tournament=tournament, person__notes=SECRET)
    change(referee.person, notes="Coached this team last season")
    conflict = RefereeTeamConflictFactory(referee=referee, reason=SECRET)
    conflict.delete()

    html, rows = _activity(host_client, tournament)
    csv_text = str(rows)
    for text in (html, csv_text):
        assert "goalkeeper" not in text
        assert "season" not in text
    assert "[redacted]" in html
    changes = [row[5] for row in rows[1:]]
    # Created and deleted snapshots and the update all show the marker, never the text.
    assert sum("[redacted]" in moved for moved in changes) == 4


def facet_referee_import_entries_redact_conflict_reasons(host_client, tournament, league):
    team = TeamFactory(league=league, name="Robonauts")
    referee = RefereeFactory(
        tournament=tournament,
        person__first_name="Mia",
        person__last_name="Schulz",
        person__notes=SECRET,
    )
    conflict = RefereeTeamConflictFactory(referee=referee, team=team, reason=SECRET)
    before = LogEntry.objects.order_by("-pk").values_list("pk", flat=True).first()

    # An overwrite whose file clears ``cannot_host`` drops the conflict.
    body = b"first_name,last_name,cannot_host,experience\nMia,Schulz,,4\n"
    host_client.post(
        url("referee_import", tournament),
        {"file": SimpleUploadedFile("refs.csv", body)},
    )
    stash = host_client.session[f"referee_import:{tournament.pk}"]
    host_client.post(
        url("referee_import_confirm", tournament),
        {"preview_id": stash["preview_id"], "confirm_overwrite": "on"},
    )

    assert not RefereeTeamConflict.objects.filter(pk=conflict.pk).exists()
    deleted = log_entries(conflict, LogEntry.Action.DELETE, pk__gt=before).get()
    assert deleted.changes_dict["reason"] == ["[redacted]", "None"]
    html, rows = _activity(host_client, tournament)
    assert "goalkeeper" not in html
    assert "goalkeeper" not in str(rows)


test_scenarios = scenario()
