"""The refreshed list follows the current placement, including tray transitions."""

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from core.models import PendingToast, TeamEvent
from soccer.tests.scheduling_helpers import at, open_field, scheduled_match

pytestmark = pytest.mark.django_db


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
def test_refreshed_rows_move_between_fields_and_the_tray(host_client, tournament, stage):
    first = open_field(tournament, name="Old field")
    second = open_field(tournament, name="New field")
    match = scheduled_match(stage, field=first)
    url = reverse("tournament:calendar_data", kwargs={"slug": tournament.slug})

    def markup():
        response = host_client.get(url)
        assert response.status_code == 200
        return response.json()["list_html"]

    before = markup()
    assert "09:00-09:25" in before and "Old field" in before
    match.scheduled_start = at(tournament, 11)
    match.field = second
    match.save()
    moved = markup()
    assert "11:00-11:25" in moved and "New field" in moved
    assert "09:00-09:25" not in moved and "Old field" not in moved
    match.scheduled_start = None
    match.field = None
    match.save()
    assert f'data-item="match:{match.pk}"' not in markup()
    match.scheduled_start = at(tournament, 10)
    match.field = first
    match.save()
    placed = markup()
    assert f'data-item="match:{match.pk}"' in placed and "10:00-10:25" in placed


@pytest.mark.sweep  # every line it runs is covered by the other tests of the file's area
def test_a_refresh_skips_the_page_shell_and_leaves_a_toast_for_the_next_page(
    host_client, host, tournament
):
    """The fragments need no context processor. Those load the shell's nav and claim the user's
    pending toasts, which a refresh cannot show."""
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="Briefing",
        starts_at=at(tournament, 9),
        ends_at=at(tournament, 10),
    )
    toast = PendingToast.objects.create(recipient=host, level="info", text="Export is ready")
    here = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})

    with CaptureQueriesContext(connection) as queries:
        reply = host_client.get(
            reverse("tournament:calendar_data", kwargs={"slug": tournament.slug}),
            {"by": "people", "next": here},
        ).json()

    assert not [q["sql"] for q in queries if "core_pendingtoast" in q["sql"]]
    toast.refresh_from_db()
    assert toast.delivered_at is None
    # The fragments still carry the row with its return URL, the days and the People filters.
    edit = reverse("tournament:team_event_edit", args=[tournament.slug, event.pk])
    assert f'href="{edit}?next={here}"' in reply["list_html"]
    assert 'data-label="Day"' in reply["day_html"] and "data-people-form" in reply["by_html"]
    pages = [host_client.get(here).content.decode() for _ in range(2)]
    assert [page.count("Export is ready") for page in pages] == [1, 0]
