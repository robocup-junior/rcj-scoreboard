"""People with roles on every calendar item (#553): a category says who it needs, the form offers
one picker per seat with the people holding that role, the calendar shows who is on an item and
who is missing, and a run gets its judge."""

import datetime
import json
import re
import zoneinfo

import pytest
from django.core.cache import cache
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils.html import escape

from core.ical import links
from core.models import EventCategory, OutboundEmail, RoleAssignment, TeamEvent
from core.publish.state import set_published
from core.team_events.notify import team_event_items
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleAssignmentFactory,
    RoleFactory,
    TeamFactory,
    UserFactory,
)
from core.tests.test_ical_team_referee import feed
from rescue.models import RunPerson
from rescue.tests.factories import RescueRunFactory
from rescue.tests.views_helpers import _run_stage
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission

pytestmark = pytest.mark.django_db


def _url(name, tournament, **kwargs):
    return reverse(f"tournament:{name}", kwargs={"slug": tournament.slug, **kwargs})


def _volunteer(tournament, first, last, role_name=None, **kwargs):
    volunteer = PersonFactory(
        tournament=tournament, first_name=first, last_name=last, user=UserFactory(), **kwargs
    )
    if role_name:
        role = RoleFactory(tournament=tournament, name=role_name)
        RoleAssignmentFactory(person=volunteer, role=role)
    return volunteer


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


def _add(client, tournament, people, key="presentation", **extra):
    day = tournament.start_date.isoformat()
    item = {"start": f"{day}T10:00", "end": f"{day}T10:30", "tables": []}
    return client.post(
        _url("team_event_create", tournament),
        {
            "name": "Talk",
            "categories": [key],
            "when": "once",
            "length": 30,
            "audience": ["everyone"],
            "items_json": json.dumps([item]),
            "people_present": "1",
            "person": [f"{role}|{person}" for role, person in people if person],
            **extra,
        },
    )


def _item(client, tournament, name="Talk"):
    data = client.get(_url("calendar_data", tournament)).json()
    return next(e for e in data["events"] if e["name"] == name)


def test_a_category_needing_two_interviewers_offers_two_seats_of_interviewers(
    host_client, tournament
):
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    _volunteer(tournament, "Uwe", "Usher", "Usher")
    category = _need_interviewers(host_client, tournament, "presentation", 2)
    category.refresh_from_db()
    assert category.needs == [{"role": "interviewer", "label": "Interviewer", "count": 2}]
    page = host_client.get(_url("event_categories", tournament)).content.decode()
    assert 'value="Interviewer"' in page

    html = host_client.get(_url("team_event_create", tournament) + "?kind=presentation")
    html = html.content.decode()
    assert _offered(html, "interviewer") == ["Ida Asker"]
    assert re.search(
        r'id="people-interviewer-label"><span[^>]*>Interviewer</span> <span[^>]*>needs 2<', html
    )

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


@pytest.mark.parametrize("key", ["soccer.interviewer", "rescue.interviewer"])
def test_a_sport_interviewer_can_take_the_interviewer_seat(host_client, tournament, key):
    sam = _volunteer(tournament, "Sam", "Scorer")
    give_permission(sam.user, tournament, key)
    _need_interviewers(host_client, tournament, "presentation", 1)
    html = host_client.get(_url("team_event_create", tournament) + "?kind=presentation")
    assert _offered(html.content.decode(), "interviewer") == ["Sam Scorer"]

    response = _add(host_client, tournament, [("interviewer", f"user:{sam.user_id}")])
    assert response.status_code == 302
    assert _item(host_client, tournament)["people"] == [
        {"role": "interviewer", "label": "Interviewer", "names": ["Sam Scorer"], "missing": 0}
    ]


def test_someone_without_the_role_cannot_take_the_seat(host_client, tournament):
    usher = _volunteer(tournament, "Uwe", "Usher", "Usher")
    _need_interviewers(host_client, tournament, "presentation", 1)
    response = _add(host_client, tournament, [("interviewer", f"user:{usher.user_id}")])
    assert response.status_code == 400
    assert "Uwe Usher does not hold the role Interviewer" in response.content.decode()
    assert not TeamEvent.objects.exists()


def test_an_added_person_keeps_their_role_and_an_edit_frees_the_seat(host_client, tournament):
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    usher = _volunteer(tournament, "Uwe", "Usher", "Usher")
    assert (
        _add(
            host_client,
            tournament,
            [("interviewer", f"user:{ida.user_id}"), ("usher", f"user:{usher.user_id}")],
            key="interview",
        ).status_code
        == 302
    )
    event = TeamEvent.objects.get()
    assert _item(host_client, tournament)["people"] == [
        {"role": "interviewer", "label": "Interviewer", "names": ["Ida Asker"], "missing": 1},
        {"role": "usher", "label": "Usher", "names": ["Uwe Usher"], "missing": 0},
    ]

    edit_url = _url("team_event_edit", tournament, pk=event.pk)
    html = host_client.get(edit_url).content.decode()
    assert _ticked(html, "interviewer", f"user:{ida.user_id}")
    assert _ticked(html, "usher", f"user:{usher.user_id}")

    day = tournament.start_date.isoformat()
    response = host_client.post(
        edit_url,
        {
            "name": "Talk",
            "categories": ["interview"],
            "audience": ["everyone"],
            "items_json": json.dumps(
                [{"start": f"{day}T10:00", "end": f"{day}T10:30", "tables": []}]
            ),
            "people_present": "1",
            "person": [f"interviewer|user:{ida.user_id}"],
        },
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    assert _item(host_client, tournament)["people"] == [
        {"role": "interviewer", "label": "Interviewer", "names": ["Ida Asker"], "missing": 1},
    ]
    assert list(TeamEvent.objects.get().staff_users.all()) == [ida.user]


def test_a_published_item_shows_the_missing_seat_to_viewers_without_drafts(
    host_client, schedule_viewer_for, tournament
):
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    assert (
        _add(
            host_client, tournament, [("interviewer", f"user:{ida.user_id}")], key="interview"
        ).status_code
        == 302
    )
    set_published(list(TeamEvent.objects.all()), "publish")
    viewer = schedule_viewer_for(tournament)  # sees the schedule, edits nothing
    assert _item(viewer, tournament)["people"] == [
        {"role": "interviewer", "label": "Interviewer", "names": ["Ida Asker"], "missing": 1}
    ]
    assert viewer.get(_url("team_event_create", tournament)).status_code == 403


def test_a_run_gets_its_judge_from_the_rescue_judges(host_client, tournament):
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
    judge_options = re.search(r'<select name="judge"[^>]*>(.*?)</select>', html, re.S).group(1)
    assert f'<option value="user:{judge.user_id}">Jo Judge</option>' in judge_options
    assert "Nils Nojudge" not in judge_options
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


def _edit(client, tournament, event, people, name="Talk", audience=("everyone",)):
    day = tournament.start_date.isoformat()
    return client.post(
        _url("team_event_edit", tournament, pk=event.pk),
        {
            "name": name,
            "categories": [event.kind],
            "audience": list(audience),
            "items_json": json.dumps(
                [{"start": f"{day}T10:00", "end": f"{day}T10:30", "tables": []}]
            ),
            "public_present": "1",
            "public": "1" if event.public else "",
            "people_present": "1",
            "person": [f"{role}|{person}" for role, person in people if person],
        },
    )


def test_published_items_read_their_seats_in_one_query_however_many(host_client, tournament):
    """Team feed, referee feed, public dashboard and reminder items over items published with
    real snapshots: the seat rows are read once per page, not per item. (These pages have
    other per-item reads, e.g. category labels and leagues; they are not about seats.)"""
    tournament.is_public = True
    tournament.save(update_fields=["is_public"])
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    rita = RefereeFactory(tournament=tournament, person__user=UserFactory())
    seat = [("referee", f"referee:{rita.pk}")]
    audience = [f"l:teams:{league.pk}"]
    team_link = links.get_or_create_link(tournament, "team", team=team)[0]
    referee_link = links.get_or_create_link(tournament, "referee", referee=rita)[0]
    dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})

    def publish_one(n):
        response = _add(
            host_client,
            tournament,
            seat,
            key="interview",
            audience=audience,
            name=f"Talk {n}",
            confirm_overlaps="1",
        )
        assert response.status_code == 302
        set_published(list(TeamEvent.objects.filter(published_at__isnull=True)), "publish")

    def counts():
        out = []
        for read in (
            lambda: feed(team_link),
            lambda: feed(referee_link),
            lambda: Client().get(dashboard),
            lambda: team_event_items(tournament),
        ):
            cache.clear()
            with CaptureQueriesContext(connection) as queries:
                read()
            out.append(sum("core_teamevent_staff_" in q["sql"] for q in queries.captured_queries))
        return out

    publish_one(0)
    counts()  # warm
    few = counts()
    for n in range(1, 6):
        publish_one(n)
    assert counts() == few
    names = {str(e["SUMMARY"]) for e in feed(referee_link)[1]}
    assert len(names) == 6  # every item reaches its seated referee


def test_a_referee_seated_after_publish_has_it_in_their_feed_and_reminders(host_client, tournament):
    league = LeagueFactory(tournament=tournament)
    team = TeamFactory(league=league)
    rita = RefereeFactory(  # with an account, so she can be told
        tournament=tournament,
        person__first_name="Rita",
        person__last_name="Ref",
        person__user=UserFactory(),
    )
    teams_only = [f"l:teams:{league.pk}"]
    added = _add(host_client, tournament, [], key="interview", audience=teams_only)
    assert added.status_code == 302
    event = TeamEvent.objects.get()
    set_published([event], "publish")
    link = links.get_or_create_link(tournament, "referee", referee=rita)[0]
    assert [str(e["SUMMARY"]) for e in feed(link)[1]] == []

    seat = [("referee", f"referee:{rita.pk}")]
    assert _edit(host_client, tournament, event, seat, audience=teams_only).status_code == 302
    assert _item(host_client, tournament)["pub"] == "published"  # teams are told nothing new
    cache.clear()  # the feed is cached per link
    assert [str(e["SUMMARY"]) for e in feed(link)[1]] == ["Talk"]
    reach = {i.scope for i in team_event_items(tournament) if i.key == f"event:{event.pk}"}
    assert reach == {("team", team.pk), ("referee", rita.pk)}


def test_someone_named_at_publish_and_seated_later_is_no_change_for_teams(host_client, tournament):
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    named = ["everyone", f"u:{ida.user_id}"]
    assert _add(host_client, tournament, [], key="interview", audience=named).status_code == 302
    event = TeamEvent.objects.get()
    set_published([event], "publish")

    seat = [("interviewer", f"user:{ida.user_id}")]
    assert _edit(host_client, tournament, event, seat).status_code == 302
    assert _item(host_client, tournament)["pub"] == "published"
    page = host_client.get(_url("team_event_edit", tournament, pk=event.pk)).content.decode()
    assert "who it is for changed" not in page


def test_a_seated_volunteer_whose_role_was_taken_away_stays_seated(host_client, tournament):
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    seat = [("interviewer", f"user:{ida.user_id}")]
    assert _add(host_client, tournament, seat, key="interview").status_code == 302
    event = TeamEvent.objects.get()
    RoleAssignment.objects.filter(person=ida).delete()

    html = host_client.get(_url("team_event_edit", tournament, pk=event.pk)).content.decode()
    assert _ticked(html, "interviewer", f"user:{ida.user_id}")
    # Only the name changes: the posted seat is what the page drew.
    assert _edit(host_client, tournament, event, seat, name="Talk 2").status_code == 302
    assert _item(host_client, tournament, "Talk 2")["people"][0]["names"] == ["Ida Asker"]


def test_seating_someone_on_a_published_item_is_staff_only(host_client, tournament):
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    assert _add(host_client, tournament, [], key="interview").status_code == 302
    event = TeamEvent.objects.get()
    set_published([event], "publish")
    assert _item(host_client, tournament)["pub"] == "published"
    mails = OutboundEmail.objects.count()

    seat = [("interviewer", f"user:{ida.user_id}")]
    assert _edit(host_client, tournament, event, seat).status_code == 302
    item = _item(host_client, tournament)
    assert item["people"][0]["names"] == ["Ida Asker"]
    assert item["pub"] == "published"  # nothing for teams to be told
    assert OutboundEmail.objects.count() == mails
    page = host_client.get(_url("team_event_edit", tournament, pk=event.pk)).content.decode()
    assert "who it is for changed" not in page


def test_seats_taken_and_freed_are_in_the_activity_log(host_client, tournament):
    ida = _volunteer(tournament, "Ida", "Asker", "Interviewer")
    seat = [("interviewer", f"user:{ida.user_id}")]
    assert _add(host_client, tournament, seat, key="interview").status_code == 302
    event = TeamEvent.objects.get()
    shown = escape(str(event.teameventuser_set.get()))
    assert shown.endswith("(interviewer)")
    activity = _url("activity", tournament)
    assert shown in host_client.get(activity + "?event=created").content.decode()

    assert _edit(host_client, tournament, event, []).status_code == 302
    assert not event.staff_users.exists()
    assert shown in host_client.get(activity + "?event=deleted").content.decode()


def test_a_refused_categories_post_keeps_the_typed_needs(host_client, tournament):
    category = EventCategory.objects.get(tournament=tournament, key="presentation")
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
    category.refresh_from_db()  # a role without a count needs one
    assert category.needs == [{"role": "judge_of_style", "label": "Judge of style", "count": 1}]


BEFORE = [("core", "0077_teamevent_place_rooms")]
AFTER = [("core", "0078_people_roles")]


def _migrate(targets):
    executor = MigrationExecutor(connection)
    executor.loader.build_graph()
    executor.migrate(targets)
    return executor.loader.project_state(targets).apps


@pytest.mark.django_db(transaction=True)
class TestMigrationPeopleRoles:
    @pytest.fixture
    def old_apps(self):
        apps = _migrate(BEFORE)
        yield apps
        executor = MigrationExecutor(connection)
        _migrate(executor.loader.graph.leaf_nodes())

    def test_staff_links_survive_as_staff_and_interviews_need_two_interviewers(self, old_apps):
        Tournament = old_apps.get_model("core", "Tournament")
        User = old_apps.get_model("core", "User")
        Category = old_apps.get_model("core", "EventCategory")
        OldEvent = old_apps.get_model("core", "TeamEvent")
        day = datetime.date(2030, 3, 14)
        tournament = Tournament.objects.create(
            name="T", slug="t-people", region="germany", start_date=day, end_date=day
        )
        Category.objects.create(tournament=tournament, key="interview", label="Interview")
        Category.objects.create(tournament=tournament, key="other", label="Other")
        user = User.objects.create(email="staff@example.test")
        start = datetime.datetime(2030, 3, 14, 10, tzinfo=datetime.UTC)
        event = OldEvent.objects.create(
            tournament=tournament,
            name="Jury",
            starts_at=start,
            ends_at=start + datetime.timedelta(minutes=30),
        )
        event.staff_users.add(user)

        new_apps = _migrate(AFTER)

        Through = new_apps.get_model("core", "TeamEventUser")
        assert list(Through.objects.values_list("teamevent_id", "user_id", "role")) == [
            (event.pk, user.pk, "")
        ]
        needs = dict(
            new_apps.get_model("core", "EventCategory")
            .objects.filter(tournament_id=tournament.pk)
            .values_list("key", "needs")
        )
        assert needs == {
            "interview": [{"role": "interviewer", "label": "Interviewer", "count": 2}],
            "other": [],
        }

        old = _migrate(BEFORE)
        assert list(
            old.get_model("core", "TeamEvent").objects.get(pk=event.pk).staff_users.all()
        ) == [old.get_model("core", "User").objects.get(pk=user.pk)]
