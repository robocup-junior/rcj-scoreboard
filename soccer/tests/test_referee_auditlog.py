"""django-auditlog coverage of the referee models, with host-only free text redacted."""

import csv
import io

import pytest
from auditlog.models import LogEntry
from auditlog.registry import auditlog
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.models import PersonAvailability
from core.tests.factories import PersonFactory, TeamFactory
from soccer.models import (
    MatchReferee,
    Referee,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
)
from soccer.tests.factories import (
    MatchRefereeFactory,
    RefereeFactory,
    RefereeTeamConflictFactory,
)
from tests.facets import cases, facet

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

# A referee's notes are its person's now; the person masks them in the log.
FREE_TEXT = [(RefereeTeamConflictFactory, "reason"), (PersonFactory, "notes")]
SECRET = "Sibling of the goalkeeper"


def _entries(obj, pk=None):
    return (
        LogEntry.objects.get_for_model(type(obj))
        .filter(object_pk=str(pk if pk is not None else obj.pk))
        .order_by("pk")
    )


def facet_referee_models_are_audited():
    registered = auditlog.get_models()
    for model in (
        Referee,
        MatchReferee,
        PersonAvailability,
        RefereeLeagueEligibility,
        RefereeTeamConflict,
    ):
        assert model in registered


def facet_match_referee_create_update_and_delete_are_audited():
    assignment = MatchRefereeFactory()
    tournament_id = assignment.match.stage.league.tournament_id
    assignment.role = MatchReferee.Role.ASSISTANT
    assignment.save()
    pk = assignment.pk
    assignment.delete()

    entries = _entries(assignment, pk)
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


def facet_host_only_free_text_is_redacted_in_the_log(factory, field):
    obj = factory(**{field: SECRET})
    setattr(obj, field, "Coached this team last season")
    obj.save()
    pk = obj.pk
    obj.delete()

    entries = _entries(obj, pk)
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


def facet_redaction_keeps_blank_values_visible(factory, field):
    obj = factory(**{field: ""})
    setattr(obj, field, SECRET)
    obj.save()
    setattr(obj, field, "")
    obj.save()

    assert [entry.changes_dict[field] for entry in _entries(obj)] == [
        ["None", ""],
        ["", "[redacted]"],
        ["[redacted]", ""],
    ]


def _activity(client, tournament):
    page = client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
    response = client.get(reverse("tournament:activity_csv", kwargs={"slug": tournament.slug}))
    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))
    return page.content.decode(), rows


def facet_activity_page_and_csv_show_redacted_text(host_client, tournament):
    LogEntry.objects.all().delete()
    referee = RefereeFactory(tournament=tournament, person__notes=SECRET)
    referee.person.notes = "Coached this team last season"
    referee.person.save()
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
    assert sum("[redacted]" in change for change in changes) == 4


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
        reverse("tournament:referee_import", kwargs={"slug": tournament.slug}),
        {"file": SimpleUploadedFile("refs.csv", body)},
    )
    stash = host_client.session[f"referee_import:{tournament.pk}"]
    host_client.post(
        reverse("tournament:referee_import_confirm", kwargs={"slug": tournament.slug}),
        {"preview_id": stash["preview_id"], "confirm_overwrite": "on"},
    )

    assert not RefereeTeamConflict.objects.filter(pk=conflict.pk).exists()
    deleted = LogEntry.objects.get_for_model(RefereeTeamConflict).get(
        pk__gt=before, object_pk=str(conflict.pk), action=LogEntry.Action.DELETE
    )
    assert deleted.changes_dict["reason"] == ["[redacted]", "None"]
    html, rows = _activity(host_client, tournament)
    assert "goalkeeper" not in html
    assert "goalkeeper" not in str(rows)


@pytest.mark.django_db
def test_scenarios(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request) as get:  # referee_models_are_audited
        facet_referee_models_are_audited()
    with facet(request) as get:  # match_referee_create_update_and_delete_are_audited
        facet_match_referee_create_update_and_delete_are_audited()
    for p0 in cases(("factory", "field"), FREE_TEXT):
        with facet(request) as get:  # host_only_free_text_is_redacted_in_the_log
            facet_host_only_free_text_is_redacted_in_the_log(**p0)
    for p0 in cases(("factory", "field"), FREE_TEXT):
        with facet(request) as get:  # redaction_keeps_blank_values_visible
            facet_redaction_keeps_blank_values_visible(**p0)
    with facet(request) as get:  # activity_page_and_csv_show_redacted_text
        facet_activity_page_and_csv_show_redacted_text(
            host_client=get("host_client"), tournament=get("tournament")
        )
    with facet(request) as get:  # referee_import_entries_redact_conflict_reasons
        facet_referee_import_entries_redact_conflict_reasons(
            host_client=get("host_client"), tournament=get("tournament"), league=get("league")
        )
