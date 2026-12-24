"""People with roles on every calendar item (#553): a category says who it needs, the form offers
one picker per seat with the people holding that role, the calendar shows who is on an item and
who is missing, and a run gets its judge."""

import datetime
import json
import re
import zoneinfo

import pytest
from django.core.cache import cache
from django.urls import reverse
from django.utils.html import escape

from core.ical import links
from core.models import EventCategory, OutboundEmail, RoleAssignment, TeamEvent
from core.people.service import event_people, needs_of, staffing
from core.publish.state import set_published
from core.team_events.notify import team_event_items
from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
    UserFactory,
)
from core.tests.ical_team_referee_helpers import feed
from core.tests.item_people_helpers import _add, _url, _volunteer
from rescue.models import RunPerson
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _run_stage
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission, pick_rows

pytestmark = pytest.mark.django_db


def _at_noon(tournament):
    """Items that do not overlap the 10:00 ones ``_add`` makes."""
    day = tournament.start_date.isoformat()
    item = {"start": f"{day}T12:00", "end": f"{day}T12:30", "tables": []}
    return {"items_json": json.dumps([item])}


def _offered(html, role):
    """The names the People pick list of ``role`` offers on the form."""
    ids = re.findall(rf'value="{re.escape(role)}\|[^"]*"[^>]*id="([^"]+)"', html)
    assert ids, f"no pick list for {role}"
    return [re.search(rf'for="{i}">([^<]*)<', html).group(1) for i in ids]


def _ticked(html, role, key):
    return re.search(rf'value="{re.escape(role)}\|{key}"[^>]*checked', html) is not None


def _need_interviewers(client, tournament, key, count):
    category = EventCategory.objects.get(tournament=tournament, key=key)
    response = client.post(
        _url("event_categories", tournament),
        {
            f"label_{category.pk}": category.label,
            f"need_label_{category.pk}": ["Interviewer", ""],
            f"need_count_{category.pk}": [str(count), ""],
        },
    )
    assert response.status_code == 302
    return category


def _item(client, tournament, name="Talk"):
    data = client.get(_url("calendar_data", tournament)).json()
    return next(e for e in data["events"] if e["name"] == name)


def _people(tournament, event):
    """The item's seats as the calendar's data endpoint states them (one end-to-end read of the
    endpoint is in each scenario; the others read the service it calls)."""
    event.refresh_from_db()
    category = EventCategory.objects.get(tournament=tournament, key=event.kind)
    return staffing(needs_of(category), event_people(tournament, [event.pk])[event.pk], {})


def test_a_category_needs_seats_and_the_form_offers_them_to_those_holding_the_role(
    host_client, tournament
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    uwe = _volunteer(tournament, "Uwe", "Usher", "Usher")
    sam = _volunteer(tournament, "Sam", "Scorer")
    ria = _volunteer(tournament, "Ria", "Rescuer")
    give_permission(sam.user, tournament, "soccer.interviewer")
    give_permission(ria.user, tournament, "rescue.interviewer")
    category = EventCategory.objects.get(tournament=tournament, key="presentation")
    # A refused categories post keeps the typed needs; a role without a count needs one.
    response = host_client.post(
        _url("event_categories", tournament),
        {
            f"label_{category.pk}": category.label,
            f"need_label_{category.pk}": ["Judge of style", "Judge of style"],
            f"need_count_{category.pk}": ["", "3"],
        },
    )
    assert response.status_code == 400
    html = response.content.decode()
    assert "Judge of style is listed twice" in html
    assert html.count('value="Judge of style"') == 2
    category.refresh_from_db()
    assert category.needs == []
    host_client.post(
        _url("event_categories", tournament),
        {
            f"label_{category.pk}": category.label,
            f"need_label_{category.pk}": ["Judge of style"],
            f"need_count_{category.pk}": [""],
        },
    )
    category.refresh_from_db()
    assert category.needs == [{"role": "judge_of_style", "label": "Judge of style", "count": 1}]

    category = _need_interviewers(host_client, tournament, "presentation", 2)
    category.refresh_from_db()
    assert category.needs == [{"role": "interviewer", "label": "Interviewer", "count": 2}]
    page = host_client.get(_url("event_categories", tournament)).content.decode()
    assert 'value="Interviewer"' in page

    # The pick list offers the holders of the role, and each sport's interviewer role fills the
    # generic interviewer seat; someone without the role is refused.
    html = host_client.get(_url("team_event_create", tournament) + "?kind=presentation")
    html = html.content.decode()
    assert sorted(_offered(html, "interviewer")) == ["Ida Asker", "Ria Rescuer", "Sam Scorer"]
    assert re.search(
        r'id="people-interviewer-label"><span[^>]*>Interviewer</span> <span[^>]*>needs 2<', html
    )
    response = _add(host_client, tournament, [("interviewer", f"user:{uwe.user_id}")])
    assert response.status_code == 400
    assert "Uwe Usher does not hold the role Interviewer" in response.content.decode()
    assert not TeamEvent.objects.exists()

    response = _add(
        host_client, tournament, [("interviewer", f"user:{ida.user_id}"), ("interviewer", "")]
    )
    assert response.status_code == 302
    item = _item(host_client, tournament)
    assert item["people"] == [
        {"role": "interviewer", "label": "Interviewer", "names": ["Ida Asker"], "missing": 1}
    ]
    event = TeamEvent.objects.get()
    assert list(event.staff_users.all()) == [ida.user]
    assert event.audience["people"] == [ida.user_id]  # it is on her schedule
    seats = [("interviewer", f"user:{sam.user_id}"), ("interviewer", f"user:{ria.user_id}")]
    assert (
        _add(host_client, tournament, seats, name="Sports", **_at_noon(tournament)).status_code
        == 302
    )
    (seat,) = _people(tournament, TeamEvent.objects.get(name="Sports"))
    assert seat["role"] == "interviewer" and seat["missing"] == 0
    assert sorted(seat["names"]) == ["Ria Rescuer", "Sam Scorer"]


@pytest.mark.sweep
def test_seats_on_a_published_item_are_staff_only_and_taken_and_freed_in_the_activity_log(
    host_client, schedule_viewer_for, tournament
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    uwe = _volunteer(tournament, "Uwe", "Usher", "Usher")
    assert _add(host_client, tournament, [], key="interview").status_code == 302
    event = TeamEvent.objects.get()
    set_published([event], "publish")
    assert event.publish_state == "published"
    mails = OutboundEmail.objects.count()
    edit_url = _url("team_event_edit", tournament, pk=event.pk)

    # Seating people on a published item is for staff: nothing for teams to be told.
    seats = [("interviewer", f"user:{ida.user_id}"), ("usher", f"user:{uwe.user_id}")]
    assert _edit(host_client, tournament, event, seats).status_code == 302
    item = _item(host_client, tournament)  # the endpoint, end to end
    assert item["people"] == [
        {"role": "interviewer", "label": "Interviewer", "names": ["Ida Asker"], "missing": 1},
        {"role": "usher", "label": "Usher", "names": ["Uwe Usher"], "missing": 0},
    ]
    assert item["pub"] == "published"
    assert OutboundEmail.objects.count() == mails
    html = host_client.get(edit_url).content.decode()
    assert "who it is for changed" not in html
    assert _ticked(html, "interviewer", f"user:{ida.user_id}")
    assert _ticked(html, "usher", f"user:{uwe.user_id}")
    # Seats taken are in the activity log ...
    usher_seat = escape(str(event.teameventuser_set.get(user=uwe.user)))
    assert usher_seat.endswith("(usher)")
    activity = _url("activity", tournament)
    assert usher_seat in host_client.get(activity + "?event=created").content.decode()
    # ... and an edit frees the seat, which the log shows too.
    seat = [("interviewer", f"user:{ida.user_id}")]
    assert _edit(host_client, tournament, event, seat).status_code == 302
    assert list(event.staff_users.all()) == [ida.user]
    assert usher_seat in host_client.get(activity + "?event=deleted").content.decode()
    # A published item shows the missing seat to viewers without drafts.
    viewer = schedule_viewer_for(tournament)  # sees the schedule, edits nothing
    assert _item(viewer, tournament)["people"] == [
        {"role": "interviewer", "label": "Interviewer", "names": ["Ida Asker"], "missing": 1}
    ]
    assert viewer.get(_url("team_event_create", tournament)).status_code == 403
    # A seated volunteer whose role was taken away stays seated.
    RoleAssignment.objects.filter(person=ida).delete()
    html = host_client.get(edit_url).content.decode()
    assert _ticked(html, "interviewer", f"user:{ida.user_id}")
    # Only the name changes: the posted seat is what the page drew.
    assert _edit(host_client, tournament, event, seat, name="Talk 2").status_code == 302
    assert _people(tournament, event)[0]["names"] == ["Ida Asker"]


def test_a_run_gets_its_judge_from_the_rescue_judges(host_client, tournament):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    judge = _volunteer(tournament, "Jo", "Judge", staff_roles=["rescue.judge"])
    _volunteer(tournament, "Nils", "Nojudge", "Usher")
    stage = _run_stage(tournament)
    start = datetime.datetime.combine(
        tournament.start_date, datetime.time(9), tzinfo=zoneinfo.ZoneInfo(tournament.timezone)
    )
    run = RescueRunFactory(stage=stage, start_time=start)
    url = reverse(
        "rescue:stage_run",
        kwargs={
            "slug": tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )
    html = host_client.get(url).content.decode()
    judge_options = pick_rows(html, "judge")
    assert (f"user:{judge.user_id}", "Jo Judge", False) in judge_options
    assert "Nils Nojudge" not in [label for _value, label, _checked in judge_options]
    version = re.search(r'name="version" value="([^"]*)"', html).group(1)

    response = host_client.post(
        url,
        {
            "field": run.field_id,
            "map": run.map_id,
            "start_time": start.strftime("%Y-%m-%d %H:%M"),
            "judge": f"user:{judge.user_id}",
            "version": version,
        },
    )
    assert response.status_code == 302
    assert list(RunPerson.objects.values_list("run_id", "user_id", "role")) == [
        (run.pk, judge.user_id, "rescue.judge")
    ]
    data = host_client.get(_url("calendar_data", tournament)).json()
    shown = next(m for m in data["matches"] if m["kind"] == "run" and m["id"] == run.pk)
    assert shown["people"] == [
        {"role": "rescue.judge", "label": "Judge", "names": ["Jo Judge"], "missing": 0}
    ]


def _edit(client, tournament, event, people, name="Talk", audience=("everyone",), hour=10):
    day = tournament.start_date.isoformat()
    return client.post(
        _url("team_event_edit", tournament, pk=event.pk),
        {
            "name": name,
            "categories": [event.kind],
            "audience": list(audience),
            "items_json": json.dumps(
                [{"start": f"{day}T{hour}:00", "end": f"{day}T{hour}:30", "tables": []}]
            ),
            "public_present": "1",
            "public": "1" if event.public else "",
            "people_present": "1",
            "person": [f"{role}|{person}" for role, person in people if person],
        },
    )


def test_someone_seated_after_publish_is_no_change_for_teams_and_a_referee_gets_it_in_the_feed(
    host_client, tournament
):
    """One scenario: each facet builds on the rows the one before made, and a world rebuilt per facet costs more than the asserts."""
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    rita = RefereeFactory(  # with an account, so she can be told
        tournament=tournament,
        person__first_name="Rita",
        person__last_name="Ref",
        person__user=UserFactory(),
    )
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    teams_only = [f"l:teams:{league.pk}"]
    named = ["everyone", f"u:{ida.user_id}"]
    assert (
        _add(host_client, tournament, [], key="interview", audience=teams_only).status_code == 302
    )
    assert (
        _add(
            host_client,
            tournament,
            [],
            key="interview",
            audience=named,
            name="Named",
            **_at_noon(tournament),
        ).status_code
        == 302
    )
    event = TeamEvent.objects.get(name="Talk")
    named_event = TeamEvent.objects.get(name="Named")
    set_published([event, named_event], "publish")
    link = links.get_or_create_link(tournament, "referee", referee=rita)[0]
    assert [str(e["SUMMARY"]) for e in feed(link)[1]] == []

    seat = [("referee", f"referee:{rita.pk}")]
    assert _edit(host_client, tournament, event, seat, audience=teams_only).status_code == 302
    assert TeamEvent.objects.get(pk=event.pk).publish_state == "published"  # teams: nothing new
    cache.clear()  # the feed is cached per link
    assert [str(e["SUMMARY"]) for e in feed(link)[1]] == ["Talk"]
    reach = {i.scope for i in team_event_items(tournament) if i.key == f"event:{event.pk}"}
    assert reach == {("team", team.pk), ("referee", rita.pk)}

    # Someone named in the audience at publish and seated later is no change for teams either.
    seat = [("interviewer", f"user:{ida.user_id}")]
    assert (
        _edit(
            host_client, tournament, named_event, seat, name="Named", audience=named, hour=12
        ).status_code
        == 302
    )
    assert TeamEvent.objects.get(pk=named_event.pk).publish_state == "published"
    page = host_client.get(_url("team_event_edit", tournament, pk=named_event.pk)).content.decode()
    assert "who it is for changed" not in page
