"""Activity logs the edits of a tournament's document type copies; the site library's rows belong
to no tournament and write no entry."""

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType

from documents.models import DocumentType
from documents.tests.factories import tournament_type

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]


def entries(row):
    return LogEntry.objects.filter(
        content_type=ContentType.objects.get_for_model(DocumentType), object_pk=str(row.pk)
    )


def test_editing_a_tournament_copy_is_logged_on_its_tournament_and_a_library_edit_is_not(
    tournament,
):
    copy = tournament_type(tournament, "poster")
    copy.name = "Our poster"
    copy.save()
    logged = entries(copy).get(action=LogEntry.Action.UPDATE)
    assert logged.additional_data["tournament_id"] == tournament.pk and "name" in logged.changes
    site = copy.source
    site.name = "Renamed in the library"
    site.save()
    assert not entries(site).exists()
