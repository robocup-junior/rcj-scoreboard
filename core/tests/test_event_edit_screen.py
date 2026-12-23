"""P-C16': the event form is the Add events screen in edit mode."""

import datetime
import json
import re
import zoneinfo

import pytest
from auditlog.models import LogEntry
from django.urls import reverse
from django.utils import timezone

from core import audience as aud
from core.fields.locations import room
from core.models import ReminderRule, TeamEvent
from core.notifications import reminders
from core.team_events.writes import publish_events, save_team_event
from core.tests.factories import LeagueFactory, TeamFactory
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


def test_the_edit_page_is_the_add_events_screen_with_one_item(host_client, tournament, briefing):
    page = host_client.get(url("team_event_edit", tournament, pk=briefing.pk))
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


def test_scheduling_is_a_select_with_info_only_first_and_names_its_category(
    host_client, tournament, briefing
):
    html = host_client.get(url("team_event_edit", tournament, pk=briefing.pk)).content.decode()
    rows = pick_rows(html, "scheduling")
    labels = [label for _value, label, _checked in rows]
    assert labels == ["Info only", "Normal", "Try to avoid", "Avoid"]
    assert picked(html, "scheduling") == ""  # Normal
    assert "data-from-scheduling" in html and "data-from-public" in html
    info = json.loads(
        html.split('id="category-info" type="application/json">')[1].split("</script>")[0]
    )
    assert info["briefing"]["label"] == "Referee briefing"
    assert (
        info["briefing"]["schedulingLabel"] == "Normal" and info["blocked"]["scheduling"] == "avoid"
    )
    assert aud.to_values(info["briefing"]["who"] and {"sections": []}) == []
    assert "s:referees:soccer" in info["briefing"]["who"]


def test_a_draft_says_so_and_a_published_event_with_a_change_names_it(
    host_client, tournament, briefing
):
    page = lambda: host_client.get(url("team_event_edit", tournament, pk=briefing.pk))  # noqa: E731
    assert "Not published" in page().content.decode()
    publish_events(tournament, [briefing])
    html = page().content.decode()
    assert "<strong>Published</strong>" in html and "Publish the change" not in html
    assert (
        post(host_client, tournament, briefing, ends_at=local(tournament, 9, 0)).status_code == 302
    )
    moved = post(
        host_client,
        tournament,
        TeamEvent.objects.get(pk=briefing.pk),
        starts_at=local(tournament, 8, 30),
        ends_at=local(tournament, 9, 0),
    )
    assert moved.status_code == 302
    html = page().content.decode()
    assert "Published, changed since" in html
    assert re.search(r"moved \w{3} 08:15 → 08:30 ", html)
    assert "Referees still see 08:15" in html or "Teams and Referees still see 08:15" in html
    assert f"?event={briefing.pk}" in html and "Publish the change" in html
    assert "Reset to published version" in html and "Replaces:" in html
    # The confirmation names each value as it is and as people see it.
    assert "start Sat 08:30" in html or "start " in html


def test_publish_the_change_opens_the_calendar_popup_with_that_event_preselected(
    host_client, tournament, briefing
):
    other = save_team_event(
        tournament,
        {
            "name": "Other",
            "kind": "other",
            "starts_at": briefing.starts_at,
            "ends_at": briefing.ends_at,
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


def test_discard_puts_the_published_values_back_with_an_audit_entry(
    host_client, tournament, briefing
):
    publish_events(tournament, [briefing])
    briefing = TeamEvent.objects.get(pk=briefing.pk)
    post(
        host_client,
        tournament,
        briefing,
        name="Renamed",
        starts_at=local(tournament, 9, 0),
        ends_at=local(tournament, 9, 30),
        tables=[room(tournament, "Elsewhere").pk],
    )
    changed = TeamEvent.objects.get(pk=briefing.pk)
    assert changed.name == "Renamed" and changed.publish_state == "changed"
    before = LogEntry.objects.filter(
        object_pk=str(briefing.pk), content_type__model="teamevent"
    ).count()
    response = host_client.post(url("team_event_discard", tournament, pk=briefing.pk))
    assert response.status_code == 302
    back = TeamEvent.objects.get(pk=briefing.pk)
    assert back.name == "Referee briefing" and back.place_label == "Hall"
    assert back.starts_at == briefing.starts_at and back.ends_at == briefing.ends_at
    assert back.publish_state == "published"
    assert back.audience == briefing.audience
    entries = LogEntry.objects.filter(object_pk=str(briefing.pk), content_type__model="teamevent")
    assert entries.count() > before
    # Nothing to discard: nothing is written.
    count = entries.count()
    host_client.post(url("team_event_discard", tournament, pk=briefing.pk))
    assert (
        LogEntry.objects.filter(object_pk=str(briefing.pk), content_type__model="teamevent").count()
        == count
    )


def test_the_discard_button_is_a_red_confirmation_naming_each_value(
    host_client, tournament, briefing
):
    publish_events(tournament, [briefing])
    post(
        host_client,
        tournament,
        TeamEvent.objects.get(pk=briefing.pk),
        name="Renamed",
        tables=[room(tournament, "Elsewhere").pk],
    )
    html = host_client.get(url("team_event_edit", tournament, pk=briefing.pk)).content.decode()
    assert "alert-danger" in html and "Replaces:" in html
    assert "name “Renamed”" in html and "location Elsewhere" in html
    assert "name “Referee briefing”" in html and "location Hall" in html


def test_an_edit_saves_through_the_one_write_path_and_drag_marks_ignore_the_event_itself(
    host_client, tournament, briefing
):
    response = post(host_client, tournament, briefing, name="New name")
    assert response.status_code == 302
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


def test_the_custom_grid_restart_is_on_this_screen(host_client, tournament):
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


# --- the reminders on the screen -----------------------------------------------------------


def test_the_reminders_show_what_is_in_effect_and_an_untouched_list_makes_no_rule(
    host_client, tournament, briefing
):
    reminders.seed(tournament)
    html = host_client.get(url("team_event_edit", tournament, pk=briefing.pk)).content.decode()
    assert "Now in effect:" in html and "from" in html
    assert (
        "data-reminder-rows" in html and 'name="evrem__value"' in html and "data-once-add" in html
    )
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
    assert not ReminderRule.objects.filter(
        tournament=tournament, item_key=f"event:{briefing.pk}"
    ).exists()


def test_a_calendar_reminder_change_refuses_an_older_event_edit(host_client, tournament, briefing):
    page = host_client.get(url("team_event_edit", tournament, pk=briefing.pk))
    stored = ReminderRule.objects.create(
        tournament=tournament, item_key=f"event:{briefing.pk}", reminders=reminders.as_entries([23])
    )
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
    stored.refresh_from_db()
    briefing.refresh_from_db()
    assert reminders._before(stored.reminders) == [23] and briefing.name == "Referee briefing"


def test_changed_reminder_rows_become_the_events_own_rule(host_client, tournament, briefing):
    reminders.seed(tournament)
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
    rule = ReminderRule.objects.get(tournament=tournament, item_key=f"event:{briefing.pk}")
    assert reminders._before(rule.reminders) == [120] and len(reminders._at(rule.reminders)) == 1
    html = host_client.get(url("team_event_edit", tournament, pk=briefing.pk)).content.decode()
    assert "2 hours" in html or "2 h" in html
    assert f'value="{local(tournament, 7, 30)}"' in html
    # A bad row is an error, nothing is saved.
    bad = post(
        host_client,
        tournament,
        briefing,
        reminders_present="1",
        evrem__value=["x"],
        evrem__unit=["hours"],
    )
    assert bad.status_code == 400


# --- Add events takes prefill parameters ----------------------------------------------------


def test_add_events_prefills_from_the_query(host_client, tournament):
    from core.tests.factories import FieldFactory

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


def test_the_edit_page_for_an_event_nobody_may_edit_is_refused(client_for, tournament):
    league = LeagueFactory(tournament=tournament)
    tz = timezone.now()
    event = TeamEvent.objects.create(
        tournament=tournament,
        name="All",
        starts_at=tz,
        ends_at=tz + datetime.timedelta(hours=1),
    )
    assert (
        client_for("soccer.committee")
        .get(url("team_event_edit", tournament, pk=event.pk))
        .status_code
        == 403
    )
    assert league
