"""Host-only free text about referees is redacted on the Activity page, its CSV and imports."""

import csv
import io

import pytest
from auditlog.models import LogEntry
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.tests.factories import TeamFactory
from soccer.models import RefereeTeamConflict
from soccer.tests.factories import RefereeFactory, RefereeTeamConflictFactory

pytestmark = pytest.mark.django_db

SECRET = "Sibling of the goalkeeper"


def _activity(client, tournament):
    page = client.get(reverse("tournament:activity", kwargs={"slug": tournament.slug}))
    response = client.get(reverse("tournament:activity_csv", kwargs={"slug": tournament.slug}))
    rows = list(csv.reader(io.StringIO(b"".join(response.streaming_content).decode())))
    return page.content.decode(), rows


def test_activity_page_and_csv_show_redacted_text(host_client, tournament):
    LogEntry.objects.all().delete()
    referee = RefereeFactory(tournament=tournament, notes=SECRET)
    referee.notes = "Coached this team last season"
    referee.save()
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


def test_referee_import_entries_redact_conflict_reasons(host_client, tournament, league):
    team = TeamFactory(league=league, name="Robonauts")
    referee = RefereeFactory(
        tournament=tournament, first_name="Mia", last_name="Schulz", notes=SECRET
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
