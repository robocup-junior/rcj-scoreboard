"""A match is scheduled on the calendar (SSC-065): the old Schedule Match URLs open the calendar
with the match selected, and the calendar's match panel sets its Important value and schedules
it automatically, its conflicts asked in the panel's notice (CA-057)."""

import pytest

from core.roles import ROLES, Cap, Role, Sport
from core.tests.factories import UserFactory
from soccer.models import Match
from soccer.tests.audit_helpers import log_entries
from soccer.tests.calendar_moves_helpers import resolve, set_importance
from soccer.tests.scheduling_helpers import at, open_field, pending_match, scheduled_match, slot_25
from tests.facets import scenario
from tests.helpers import change, give_permission, post_json, url

pytestmark = pytest.mark.django_db


def _calendar(match):
    tournament = match.stage.league.tournament
    return url("calendar", tournament)


@pytest.fixture
def scheduler_client(client, tournament, monkeypatch):
    """A client whose role changes the schedule but may not assign referees."""
    role = Role(
        "soccer.test_scheduler",
        Sport.SOCCER,
        "Scheduler",
        "Test only: changes the schedule, assigns no referees.",
        frozenset({Cap.SCHEDULE_VIEW, Cap.SCHEDULE_EDIT}),
    )
    monkeypatch.setitem(ROLES, role.key, role)
    user = UserFactory()
    give_permission(user, tournament, role.key)
    client.force_login(user)
    return client


# --- the old URLs --------------------------------------------------------------------------------


def facet_old_schedule_match_urls_redirect_to_the_calendar_with_the_match_selected(
    host_client, stage
):
    match = pending_match(stage)
    selected = f"{_calendar(match)}?select=match:{match.pk}"
    for response in (
        host_client.get(url("soccer:match_schedule", match) + "?next=/elsewhere/"),
        host_client.post(url("soccer:match_schedule", match), {"version": match.version}),
    ):
        assert response.status_code == 302 and response["Location"] == selected
    match.refresh_from_db()
    assert match.version == 0  # the old form's post writes nothing now


def facet_the_match_page_schedules_on_the_calendar(host_client, stage):
    match = scheduled_match(stage, field=open_field(stage.league.tournament))
    page = host_client.get(url("soccer:match_edit", match)).content.decode()
    assert f'href="{_calendar(match)}?select=match:{match.pk}">Schedule on the calendar<' in page


def facet_the_calendar_page_carries_the_match_panel(host_client, stage):
    page = host_client.get(_calendar(pending_match(stage))).content.decode()
    assert "data-match-panel" in page and 'name="importance"' in page
    assert ">Schedule automatically<" in page
    notice = page[page.index("data-mp-notice") :]
    # The single-item override sits inside the conflict notice.
    assert notice.index(">Schedule it anyway<") < notice.index("</div>")


# --- the Important value -------------------------------------------------------------------------


def facet_the_important_value_is_set_kept_and_cleared_on_the_calendar(host_client, stage):
    match = pending_match(stage)
    response = set_importance(host_client, match, "important")
    assert response.status_code == 200 and "Important" in response.json()["message"]
    match.refresh_from_db()
    assert match.importance_override == 0.8
    entry = log_entries(match).last()
    assert entry.changes_dict["importance_override"] == ["None", "0.8"]
    # Sent as the choice it already is: a finer value set elsewhere is kept.
    Match.objects.filter(pk=match.pk).update(importance_override=0.65)
    assert set_importance(host_client, match, "important").status_code == 200
    match.refresh_from_db()
    assert match.importance_override == 0.65
    assert set_importance(host_client, match, "normal").status_code == 200
    match.refresh_from_db()
    assert match.importance_override == 0.2
    assert set_importance(host_client, match, "").status_code == 200
    match.refresh_from_db()
    assert match.importance_override is None
    assert set_importance(host_client, match, "urgent").status_code == 400


def facet_the_important_value_needs_the_edit_capability_and_the_current_version(
    host_client, schedule_viewer_for, stage
):
    match = pending_match(stage)
    viewer = schedule_viewer_for(stage.league.tournament)
    assert set_importance(viewer, match, "important").status_code == 403
    match.refresh_from_db()
    payload_version = match.version
    Match.objects.filter(pk=match.pk).update(version=payload_version + 1)  # someone else saved
    stale = post_json(
        host_client,
        url("calendar_importance", stage),
        {"match": match.pk, "version": payload_version, "importance": "important"},
    )
    assert stale.status_code == 409 and stale.json()["stale"]
    match.refresh_from_db()
    assert match.importance_override is None
    malformed = post_json(
        host_client,
        url("calendar_importance", stage),
        {"match": match.pk, "version": match.version, "importance": ["important"]},
    )
    assert malformed.status_code == 400


# --- Schedule automatically ----------------------------------------------------------------------


def facet_schedule_automatically_places_only_this_match(host_client, stage):
    tournament = stage.league.tournament
    slot_25(tournament)
    change(tournament.schedule_template, referees_per_match=0)
    field = open_field(tournament)
    blocker = scheduled_match(stage, field=field)
    match = pending_match(stage)
    other = pending_match(stage)
    response = resolve(host_client, match)
    assert response.status_code == 200
    assert response.json()["message"].startswith(f"Scheduled {match.code} automatically: ")
    match.refresh_from_db()
    blocker.refresh_from_db()
    assert match.scheduled_start == at(tournament, 9, 25) and match.field == field
    assert blocker.scheduled_start == at(tournament, 9) and blocker.version == 0
    other.refresh_from_db()
    assert match.version == 1
    assert other.scheduled_start is None and other.version == 0


def facet_a_refused_schedule_automatically_changes_nothing(host_client, stage):
    tournament = stage.league.tournament
    match = scheduled_match(stage, field=open_field(tournament))
    change(tournament.schedule_template, autoplace_enabled=False)
    before = (match.scheduled_start, match.field_id, match.version)
    response = resolve(host_client, match)
    assert response.status_code == 400
    assert "Automatic scheduling is disabled" in response.json()["error"]
    match.refresh_from_db()
    assert (match.scheduled_start, match.field_id, match.version) == before


def facet_schedule_automatically_needs_the_right_to_assign_referees(scheduler_client, stage):
    open_field(stage.league.tournament)
    match = pending_match(stage)
    response = resolve(scheduler_client, match)
    assert response.status_code == 403 and "referees" in response.json()["error"]
    match.refresh_from_db()
    assert match.scheduled_start is None


test_schedule_match_redirect = scenario("host_client", "stage")
