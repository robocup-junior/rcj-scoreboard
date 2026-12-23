"""P-C16': the event form is the Add events screen in edit mode."""

import datetime
import json
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core import audience as aud
from core.fields.locations import room
from core.models import ReminderRule, TeamEvent
from core.notifications import reminders
from core.team_events.writes import save_team_event
from core.tests.factories import FieldFactory, LeagueFactory, TeamFactory
from tests.helpers import as_edit_event, pick_rows, picked, publish_items, publish_keys

pytestmark = pytest.mark.django_db


def url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def local(tournament, hour, minute=0):
    return f"{tournament.start_date.isoformat()}T{hour:02d}:{minute:02d}"


@pytest.fixture
def briefing(tournament):
    league = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="SE")
    TeamFactory(league=league)
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    start = datetime.datetime.combine(tournament.start_date, datetime.time(8, 15), tzinfo=tz)
    audience = aud.from_values([f"l:teams:{league.pk}", "s:referees:soccer"], tournament)
    event = save_team_event(
        tournament,
        {
            "name": "Referee briefing",
            "kind": "briefing",
            "starts_at": start,
            "ends_at": start + datetime.timedelta(minutes=30),
            "fields": [room(tournament, "Hall")],
            "audience": audience,
        },
        confirm=True,
    )
    return TeamEvent.objects.get(pk=event.pk)


def post(client, tournament, event, **extra):
    data = {
        "name": event.name,
        "kind": event.kind,
        "starts_at": local(tournament, 8, 15),
        "ends_at": local(tournament, 8, 45),
        "audience": aud.to_values(event.audience),
        "public_present": "1",
        "scheduling": event.scheduling,
        **extra,
    }
    # The edit screen takes the locations from its picker, not from the placed item.
    form = {**as_edit_event(data), "tables": extra.get("tables", [])}
    return client.post(url("team_event_edit", tournament, pk=event.pk), form)


def test_the_edit_screen_from_draft_to_published_changed_and_discarded(
    host_client, client_for, tournament, briefing
):
    """One event through its life on the edit screen: the screen itself, an edit, the publish
    popup, a published event with a change, the discard, then the custom grid restart, the
    prefill of Add events and an event nobody may edit. (It is one scenario because each step
    builds on the event the one before left: a briefing costs a league, a team and a save.)"""
    edit = url("team_event_edit", tournament, pk=briefing.pk)
    page = host_client.get(edit)
    assert page.status_code == 200
    assert "team_events/add_events.html" in [t.name for t in page.templates]
    html = page.content.decode()
    assert 'data-edit="1"' in html and f'data-exclude-event="{briefing.pk}"' in html
    items = json.loads(page.context["form"]["items_json"].value())
    assert (
        len(items) == 1
        and items[0]["start"].endswith("T08:15")
        and items[0]["end"].endswith("T08:45")
    )
    # No When block and no Day / Start / End form fields (the page's own Day and From-to inputs
    # write items_json); the small calendar, with the event itself hidden in it.
    assert (
        "data-when>" not in html and 'name="starts_at"' not in html and 'name="length"' not in html
    )
    assert "data-item-day" in html and "data-item-from" in html and "data-item-to" in html
    assert html.count('id="cal-app"') == 1 and 'data-window="1"' in html
    assert f'data-hide-item="event:{briefing.pk}"' in html
    assert "data-edit-line" in html and "Calendar</a> &rarr; Referee briefing" in html
    # One action row (the one-column layout: tests/browser/test_mini_calendar.py).
    actions = html[html.index('class="item-actions"') :]
    assert actions.index(">Save</button>") < actions.index("Cancel the calendar item")
    assert actions.index("Cancel the calendar item") < actions.index(">Delete</a>")
    assert "Not published" in html
    # Scheduling is a select with Info only first, and names its category.
    rows = pick_rows(html, "scheduling")
    assert [label for _value, label, _checked in rows] == [
        "Info only",
        "Normal",
        "Try to avoid",
        "Avoid",
    ]
    assert picked(html, "scheduling") == ""  # Normal
    assert "data-from-scheduling" in html and "data-from-public" in html
    info = json.loads(
        html.split('id="category-info" type="application/json">')[1].split("</script>")[0]
    )
    assert info["briefing"]["label"] == "Referee briefing"
    assert (
        info["briefing"]["schedulingLabel"] == "Normal" and info["blocked"]["scheduling"] == "avoid"
    )
    assert "s:referees:soccer" in info["briefing"]["who"]

    # An edit saves through the one write path, and drag marks ignore the event itself.
    hall = [room(tournament, "Hall").pk]
    assert post(host_client, tournament, briefing, name="New name", tables=hall).status_code == 302
    saved = TeamEvent.objects.get(pk=briefing.pk)
    assert saved.name == "New name" and saved.audience == briefing.audience
    probe = host_client.post(
        url("event_probe", tournament),
        json.dumps(
            {
                "audience": aud.to_values(briefing.audience),
                "kind": "briefing",
                "exclude_event": briefing.pk,
                "items": [
                    {
                        "start": local(tournament, 8, 15),
                        "end": local(tournament, 8, 45),
                        "tables": [],
                    }
                ],
            }
        ),
        content_type="application/json",
    ).json()
    assert probe["items"][0]["level"] == "ok"

    # Publish the change opens the calendar popup with that event preselected.
    other = save_team_event(
        tournament,
        {
            "name": "Other",
            "kind": "other",
            "starts_at": briefing.starts_at + datetime.timedelta(hours=5),
            "ends_at": briefing.ends_at + datetime.timedelta(hours=5),
            "audience": briefing.audience,
        },
        confirm=True,
    )
    response = host_client.get(url("team_event_publish", tournament) + f"?event={briefing.pk}")
    assert publish_keys(response) == [f"event:{briefing.pk}"]
    assert response["Location"].endswith(f"?publish=event:{briefing.pk}")
    assert publish_items(host_client, tournament, [("event", briefing.pk)]).status_code == 200
    assert TeamEvent.objects.get(pk=briefing.pk).published_at is not None
    assert TeamEvent.objects.get(pk=other.pk).published_at is None
    html = host_client.get(edit).content.decode()
    assert "<strong>Published</strong>" in html and "Publish the change" not in html

    # A published event with a change names it, and the discard names each value.
    published = TeamEvent.objects.get(pk=briefing.pk)
    moved = post(
        host_client,
        tournament,
        published,
        name="Renamed",
        starts_at=local(tournament, 8, 30),
        ends_at=local(tournament, 9, 0),
        tables=[room(tournament, "Elsewhere").pk],
    )
    assert moved.status_code == 302
    assert TeamEvent.objects.get(pk=briefing.pk).publish_state == "changed"
    html = host_client.get(edit).content.decode()
    assert "Published, changed since" in html
    assert "moved 08:15 -&gt; 08:30" in html
    assert "Referees still see 08:15" in html or "Teams and Referees still see 08:15" in html
    assert f"?event={briefing.pk}" in html and "Publish the change" in html
    assert "Reset to published version" in html and "Replaces:" in html
    assert "alert-danger" in html
    assert "name “Renamed”" in html and "location Elsewhere" in html
    assert "name “New name”" in html and "location Hall" in html

    # Discard puts the published values back with an audit entry; with nothing to discard,
    # nothing is written.
    def log_count():
        return LogEntry.objects.filter(
            object_pk=str(briefing.pk), content_type__model="teamevent"
        ).count()

    before = log_count()
    assert (
        host_client.post(url("team_event_discard", tournament, pk=briefing.pk)).status_code == 302
    )
    back = TeamEvent.objects.get(pk=briefing.pk)
    assert back.name == "New name" and back.place_label == "Hall"
    assert back.starts_at == briefing.starts_at and back.ends_at == briefing.ends_at
    assert back.publish_state == "published"
    assert back.audience == briefing.audience
    assert log_count() > before
    count = log_count()
    host_client.post(url("team_event_discard", tournament, pk=briefing.pk))
    assert log_count() == count

    # The custom grid restart is on this screen.
    league = LeagueFactory(tournament=tournament, league_type="soccer")
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    start = datetime.datetime.combine(tournament.start_date, datetime.time(10), tzinfo=tz)
    event = save_team_event(
        tournament,
        {
            "name": "Photo",
            "kind": "blocked",
            "starts_at": start,
            "ends_at": start + datetime.timedelta(minutes=30),
            "scheduling": "avoid",
            "grid_after": "restart",
            "audience": aud.from_values([f"l:teams:{league.pk}"], tournament),
        },
        confirm=True,
    )
    html = host_client.get(url("team_event_edit", tournament, pk=event.pk)).content.decode()
    assert 'name="custom_start"' in html and 'name="grid_after"' in html
    done = host_client.post(
        url("team_event_edit", tournament, pk=event.pk),
        as_edit_event(
            {
                "name": "Photo",
                "kind": "blocked",
                "starts_at": local(tournament, 10),
                "ends_at": local(tournament, 10, 30),
                "scheduling": "avoid",
                "grid_after": "custom",
                "custom_start": local(tournament, 10, 45),
                "audience": [f"l:teams:{league.pk}"],
                "public_present": "1",
            }
        ),
    )
    assert done.status_code == 302
    event.refresh_from_db()
    assert event.grid_after == "custom" and event.custom_start.minute == 45

    # Add events takes prefill parameters.
    table = FieldFactory(tournament=tournament)
    page = host_client.get(
        url("team_event_create", tournament)
        + f"?name=Award+ceremony&categories=ceremony,award&length=45&table={table.pk}&day={tournament.start_date.isoformat()}"
    )
    initial = page.context["form"].initial
    assert initial["name"] == "Award ceremony" and initial["categories"] == ["ceremony", "award"]
    assert initial["length"] == 45 and initial["tables"] == [str(table.pk)]
    assert page.context["prefill"]["day"] == tournament.start_date.isoformat()
    assert 'value="Award ceremony"' in page.content.decode()

    # The edit page for an event nobody may edit is refused.
    now = timezone.now()
    everyone = TeamEvent.objects.create(
        tournament=tournament, name="All", starts_at=now, ends_at=now + datetime.timedelta(hours=1)
    )
    committee = client_for("soccer.committee")
    assert committee.get(url("team_event_edit", tournament, pk=everyone.pk)).status_code == 403


# --- the reminders on the screen -----------------------------------------------------------


def test_the_reminders_on_the_edit_screen(host_client, tournament, briefing):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    reminders.seed(tournament)
    edit = url("team_event_edit", tournament, pk=briefing.pk)
    html = host_client.get(edit).content.decode()
    assert "Now in effect:" in html and "from" in html
    assert (
        "data-reminder-rows" in html and 'name="evrem__value"' in html and "data-once-add" in html
    )
    # An untouched list makes no rule for the event.
    rows = {"evrem__value": [], "evrem__unit": []}
    effective = reminders.effective_with_source(
        reminders.load_rules(tournament),
        __import__("core.notifications.reminders_describe", fromlist=["x"])
        .selection(tournament, [f"event:{briefing.pk}"])[0]
        .target,
    )
    for minutes in effective.befores:
        value, unit = reminders.split(minutes)
        rows["evrem__value"].append(str(value))
        rows["evrem__unit"].append(unit)
    post(host_client, tournament, briefing, reminders_present="1", **rows)
    key = f"event:{briefing.pk}"
    assert not ReminderRule.objects.filter(tournament=tournament, item_key=key).exists()
    # Changed rows become the event's own rule; a bad row is an error and saves nothing.
    response = post(
        host_client,
        tournament,
        briefing,
        reminders_present="1",
        evrem__value=["2"],
        evrem__unit=["hours"],
        evrem_at=[local(tournament, 7, 30)],
    )
    assert response.status_code == 302
    rule = ReminderRule.objects.get(tournament=tournament, item_key=key)
    assert reminders._before(rule.reminders) == [120] and len(reminders._at(rule.reminders)) == 1
    page = host_client.get(edit)
    html = page.content.decode()
    assert "2 hours" in html or "2 h" in html
    assert f'value="{local(tournament, 7, 30)}"' in html
    bad = post(
        host_client,
        tournament,
        briefing,
        reminders_present="1",
        evrem__value=["x"],
        evrem__unit=["hours"],
    )
    assert bad.status_code == 400
    # A calendar reminder change refuses an older event edit.
    rule.reminders = reminders.as_entries([23])
    rule.save()
    response = post(
        host_client,
        tournament,
        briefing,
        name="New name",
        reminders_present="1",
        token=page.context["form"]["token"].value(),
        reminder_token=page.context["reminder_token"],
        evrem__value=["2"],
        evrem__unit=["hours"],
    )
    assert response.status_code == 409
    assert response.context["reminder_rows"] == reminders.rows([120])
    assert response.context["reminder_token"] == page.context["reminder_token"]
    rule.refresh_from_db()
    briefing.refresh_from_db()
    assert reminders._before(rule.reminders) == [23] and briefing.name == "Referee briefing"
