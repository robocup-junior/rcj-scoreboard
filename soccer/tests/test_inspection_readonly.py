"""A recorded inspection is never changed afterwards; a new inspection starts empty (IN-04.ro-*)."""

import datetime as dt
import re
from urllib.parse import quote

import pytest
from auditlog.models import LogEntry
from django.contrib import admin
from django.urls import reverse

from core.models import StaffGrant
from core.roles import CAP_LABELS, Cap
from core.tests.factories import TeamFactory, UserFactory
from inspection.models import (
    Inspection,
    InspectionCondition,
    InspectionResult,
)
from inspection.tests.factories import (
    InspectionFactory,
    LeagueInspectionFactory,
    RobotFactory,
)
from soccer.inspection_gate import match_clearances, match_occasion
from soccer.models import Match
from soccer.tests.factories import MatchFactory
from soccer.tests.test_inspection_views import FULL_PASS, robot_url

pytestmark = pytest.mark.django_db

FAIL_BODY = {**FULL_PASS, "result": "fail", "crit_handle": "false", "notes": "bent handle"}
CONDITIONAL_BODY = {**FULL_PASS, "result": "conditional", "conditions": "Tape the handle"}


@pytest.fixture
def profile(league):
    return LeagueInspectionFactory(league=league, category="infrared", robots_per_team=1)


@pytest.fixture
def team(league):
    return TeamFactory(league=league)


def client_as(client, tournament, role):
    user = UserFactory(is_superuser=role == "superuser")
    if role not in ("superuser",):
        StaffGrant.objects.create(user=user, tournament=tournament, role=role)
    client.force_login(user)
    return client


@pytest.fixture(params=["soccer.inspector", "soccer.committee", "organizer", "superuser"])
def anyone(request, client, tournament, host_client):
    if request.param == "organizer":
        return host_client
    return client_as(client, tournament, request.param)


@pytest.fixture
def inspector(client, tournament):
    return client_as(client, tournament, "soccer.inspector")


def html(response):
    return response.content.decode()


def record_url(team, inspection, **query):
    """The read-only page of a recorded inspection."""
    return robot_url(team, inspection=inspection.pk, **query)


# clause: IN-04.ro-1
def test_a_recorded_inspection_is_shown_read_only_to_everyone(anyone, team, profile):
    inspection = InspectionFactory(robot=RobotFactory(team=team, number=1), notes="looks fine")
    page = html(anyone.get(record_url(team, inspection)))
    assert "looks fine" in page
    assert 'id="insp-form"' not in page and 'name="result"' not in page
    assert ">New inspection</a>" in page


# clause: IN-04.ro-1
def test_todays_record_is_marked_today_and_an_earlier_day_cannot_start_a_new_inspection(
    anyone, tournament, team, profile
):
    from inspection.service import tournament_today

    today = tournament_today(tournament)
    day = today - dt.timedelta(days=1)
    robot = RobotFactory(team=team, number=1)
    InspectionFactory(robot=robot, inspection_date=today)
    earlier = InspectionFactory(robot=robot, inspection_date=day)
    resp = anyone.get(robot_url(team))
    assert [h["today"] for h in resp.context["sections"][0]["history"]] == [True, False]
    assert 'id="insp-form"' not in html(resp)
    page = html(anyone.get(record_url(team, earlier)))
    assert 'id="insp-form"' not in page and ">New inspection</a>" not in page


# clause: IN-04.ro-4
def test_a_new_inspection_opens_empty_and_replaces_the_record(inspector, team, profile):
    assert inspector.post(robot_url(team), CONDITIONAL_BODY).status_code == 302
    record = Inspection.objects.get()
    page = html(inspector.get(robot_url(team, new=1)))
    assert 'id="insp-form"' in page
    form = page.split('id="insp-form"')[1].split("</form>")[0]
    assert "Tape the handle" not in form and "1490" not in form and 'value="12"' not in form
    assert 'name="result"' in page and "checked" not in form  # the result select sits in the bar
    result = page.split('name="result"')[1].split("</select>")[0]
    assert result.count("selected") == 1 and 'value="" selected>Result' in result
    # Saving replaces the current record; one record per robot and day stays.
    assert inspector.post(robot_url(team), FAIL_BODY).status_code == 302
    record.refresh_from_db()
    assert Inspection.objects.count() == 1
    assert (record.result, record.notes) == ("fail", "bent handle")
    assert record.conditions.count() == 0  # nothing carried over
    # The previous state is in the audit log.
    assert LogEntry.objects.filter(object_pk=str(record.pk), changes__has_key="notes").count() >= 1


def _every_game_match(team, stage):
    LeagueInspectionFactory(
        league=team.league, category="infrared", robots_per_team=1, mode="every_game"
    )
    return MatchFactory(
        stage=stage,
        home_team=team,
        scheduled_start=dt.datetime.now(dt.UTC) + dt.timedelta(hours=1),
    )


# clause: IN-04.ro-4
def test_a_new_inspection_for_the_same_match(inspector, team, stage):
    match = _every_game_match(team, stage)
    key = match_occasion(match)
    body = {**FULL_PASS, "occasion": key}
    assert inspector.post(robot_url(team), body).status_code == 302
    record = Inspection.objects.get()
    shown = html(inspector.get(record_url(team, record)))
    assert 'id="insp-form"' not in shown
    assert f"new=1&amp;occasion={quote(key)}" in shown
    fresh = html(inspector.get(robot_url(team, new=1, occasion=key)))
    assert 'id="insp-form"' in fresh and f'name="occasion" value="{key}"' in fresh
    assert inspector.post(robot_url(team), {**body, "result": "fail"}).status_code == 302
    assert Inspection.objects.get(occasion=key).result == "fail"


# clause: IN-04.ro-1
def test_a_match_record_of_an_earlier_day_is_shown_read_only(inspector, tournament, team, stage):
    from inspection.service import tournament_today

    match = _every_game_match(team, stage)
    yesterday = tournament_today(tournament) - dt.timedelta(days=1)
    record = InspectionFactory(
        robot=RobotFactory(team=team, number=1),
        occasion=match_occasion(match),
        inspection_date=yesterday,
        notes="checked the evening before",
    )
    shown = html(inspector.get(record_url(team, record)))
    assert 'id="insp-form"' not in shown
    assert "checked the evening before" in shown and f"Before match {match.label}" in shown


# clause: IN-04.ro-7
def test_compare_on_a_match_record_keeps_new_inspection_on_that_match(
    inspector, tournament, team, stage
):
    match = _every_game_match(team, stage)
    assert (
        inspector.post(
            robot_url(team), {**FULL_PASS, "occasion": match_occasion(match)}
        ).status_code
        == 302
    )
    record = Inspection.objects.get(occasion=match_occasion(match))
    page = html(inspector.get(record_url(team, record, compare=record.pk)))
    assert f"new=1&amp;occasion={quote(match_occasion(match))}" in page
    assert 'href="' + robot_url(team, new=1).replace("&", "&amp;") + '"' not in page


def test_an_identical_new_inspection_is_still_in_the_audit_log(inspector, team, league):
    # A checklist with no items: the same inspector records the same result twice. Nothing
    # but the time differs, and the second inspection must still leave an entry.
    LeagueInspectionFactory(league=league, category="rescue_line", robots_per_team=1)
    assert inspector.post(robot_url(team), {"result": "pass"}).status_code == 302
    assert inspector.post(robot_url(team), {"result": "pass"}).status_code == 302
    record = Inspection.objects.get()
    entries = LogEntry.objects.get_for_object(record)
    assert [e.action for e in entries.order_by("pk")] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
    ]


# clause: IN-04.ro-5
def test_only_the_current_record_counts(inspector, team, stage, profile):
    match = MatchFactory(stage=stage, home_team=team)

    def needs():
        match_obj = Match.objects.select_related(
            "stage__league__tournament", "home_team", "away_team"
        ).get(pk=match.pk)
        return [str(n) for n in match_clearances([match_obj])[(match.pk, "home")].robots[0].needs]

    assert inspector.post(robot_url(team), FAIL_BODY).status_code == 302
    assert "failed" in needs()
    assert inspector.post(robot_url(team), FULL_PASS).status_code == 302
    assert needs() == []  # a new Pass after a Fail makes the robot ready
    assert inspector.post(robot_url(team), FAIL_BODY).status_code == 302
    assert "failed" in needs()  # a new Fail after a Pass blocks it


# clause: IN-04.ro-6
def test_clearing_a_conditional_keeps_its_result_and_answers(host_client, team, profile):
    assert host_client.post(robot_url(team), CONDITIONAL_BODY).status_code == 302
    record = Inspection.objects.get()
    answers = list(record.results.order_by("criterion_key").values())
    resp = host_client.post(
        reverse(
            "inspection:robot_clear",
            kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk},
        ),
        {"robot": 1, "inspection": record.pk, "clear_note": "Taped it"},
    )
    assert resp.status_code == 302
    record.refresh_from_db()
    assert (record.result, record.cleared_how, record.clear_note) == (
        "conditional",
        "committee",
        "Taped it",
    )
    assert list(record.results.order_by("criterion_key").values()) == answers
    assert list(record.conditions.values_list("text", flat=True)) == ["Tape the handle"]


# clause: IN-04.ro-6
def test_a_condition_confirmed_at_the_match_keeps_result_and_answers(
    host_client, team, stage, profile
):
    match = MatchFactory(stage=stage, home_team=team)
    assert host_client.post(robot_url(team), CONDITIONAL_BODY).status_code == 302
    record = Inspection.objects.get()
    condition = record.conditions.get()
    answers = list(record.results.order_by("criterion_key").values())
    resp = host_client.post(
        reverse(
            "soccer:match_inspection_confirm",
            kwargs={"slug": team.league.tournament.slug, "number": match.number},
        ),
        {"condition": [condition.pk]},
    )
    assert resp.status_code == 302
    condition.refresh_from_db()
    record.refresh_from_db()
    assert condition.met_at is not None and condition.met_occasion == match_occasion(match)
    assert record.result == "conditional"
    assert list(record.results.order_by("criterion_key").values()) == answers


# clause: IN-04.ro-7
def test_compare_works_on_the_current_record(inspector, team, profile):
    inspector.post(robot_url(team), FULL_PASS)
    record = Inspection.objects.get()
    page = html(inspector.get(record_url(team, record, compare=record.pk)))
    assert "Hide the comparison" in page and "data-comparison-cell" in page


# clause: IN-04.ro-8
def test_django_admin_shows_inspection_records_view_only(rf):
    request = rf.get("/")
    request.user = UserFactory(is_superuser=True, is_staff=True)
    for model in (Inspection, InspectionResult):
        model_admin = admin.site._registry[model]
        assert not model_admin.has_add_permission(request)
        assert not model_admin.has_change_permission(request)
        assert not model_admin.has_delete_permission(request)
        assert model_admin.has_view_permission(request)
    assert InspectionCondition not in admin.site._registry  # not reachable in admin at all


# clause: IN-04.ro-8
def test_admin_cannot_change_or_delete_an_inspection_over_http(client, team, profile):
    record = InspectionFactory(robot=RobotFactory(team=team, number=1))
    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    change = reverse("admin:inspection_inspection_change", args=[record.pk])
    assert client.get(change).status_code == 200  # view only
    assert client.post(change, {"result": "fail"}).status_code == 403
    assert (
        client.post(reverse("admin:inspection_inspection_delete", args=[record.pk])).status_code
        == 403
    )
    assert client.get(reverse("admin:inspection_inspection_add")).status_code == 403
    record.refresh_from_db()
    assert record.result == "pass"


# clause: IN-04.ro-9
def test_the_override_right_reads_clear_open_conditions_remove_surplus_robots():
    assert CAP_LABELS[Cap.INSPECTION_OVERRIDE] == "Clear open conditions of an inspection"


# clause: IN-04.ro-10
def test_removing_a_team_marks_its_inspection_entry(host_client, team, profile):
    record = InspectionFactory(robot=RobotFactory(team=team, number=1))
    host_client.post(
        reverse(
            "tournament:team_delete",
            kwargs={
                "slug": team.league.tournament.slug,
                "abbrev": team.league.abbrev,
                "pk": team.pk,
            },
        )
    )
    entry = LogEntry.objects.get(
        object_pk=str(record.pk), action=LogEntry.Action.DELETE, content_type__model="inspection"
    )
    assert entry.additional_data["removed_with"] == "team"
    other = LogEntry.objects.filter(content_type__model="team", action=LogEntry.Action.DELETE)
    assert "removed_with" not in other.get().additional_data  # the team's own entry is unmarked


# clause: IN-04.ro-10
def test_a_plain_save_leaves_no_removal_marker(inspector, team, profile):
    inspector.post(robot_url(team), FULL_PASS)
    inspector.post(robot_url(team), FAIL_BODY)
    assert not any("removed_with" in (e.additional_data or {}) for e in LogEntry.objects.all())


def _conditional_page(client, team, **kw):
    inspection = InspectionFactory(
        robot=RobotFactory(team=team, number=1), result=Inspection.Result.CONDITIONAL, **kw
    )
    return inspection, client


# clause: IN-04.ro-6
def test_the_read_only_page_shows_an_open_condition_as_open(anyone, team, profile):
    inspection, _ = _conditional_page(anyone, team)
    InspectionCondition.objects.create(inspection=inspection, text="Tape the handle")
    page = html(anyone.get(record_url(team, inspection)))
    assert "Tape the handle" in page and ">open</span>" in page
    assert "data-met" not in page and "data-cleared" not in page


# clause: IN-04.ro-6
def test_the_read_only_page_shows_a_cleared_condition_with_who_when_and_why(anyone, team, profile):
    from inspection.service import clear_open_conditional

    inspection, _ = _conditional_page(anyone, team)
    InspectionCondition.objects.create(inspection=inspection, text="Tape the handle")
    clearer = UserFactory(first_name="Cora", last_name="Mittee")
    clear_open_conditional(inspection, user=clearer, note="Fixed in the pit")
    page = html(anyone.get(record_url(team, inspection)))
    assert "data-cleared" in page and ">open</span>" not in page
    assert re.search(r"cleared by Cora Mittee, \d{1,2} \w{3} \d\d:\d\d", page)
    assert "Fixed in the pit" in page
    assert "Conditional (cleared)" not in page and "✓ Pass" in page


# clause: IN-08.q29
def test_the_clearing_note_is_plain_text_with_no_label(anyone, team, profile):
    from inspection.service import clear_open_conditional

    inspection, _ = _conditional_page(anyone, team)
    InspectionCondition.objects.create(inspection=inspection, text="Tape the handle")
    clear_open_conditional(inspection, user=UserFactory(), note="Fixed in the pit")
    page = html(anyone.get(record_url(team, inspection)))
    # The conditions heading, then the note on its own: nothing in front of it.
    shown = re.search(
        r'<div class="mre-toolbar-label">Conditions · cleared [^<]*</div>\s*'
        r"<p[^>]*data-clear-note>(.*?)</p>",
        page,
        re.S,
    )
    assert shown is not None and shown.group(1) == "Fixed in the pit"
    assert not re.search(r"Note:|Reason:|Why:", page)


# clause: IN-04.ro-6
def test_the_read_only_page_shows_a_condition_met_at_a_match(anyone, team, profile, stage):
    inspection, _ = _conditional_page(anyone, team)
    match = MatchFactory(stage=stage)
    InspectionCondition.objects.create(
        inspection=inspection,
        text="Tape the handle",
        met_at=dt.datetime.now(dt.UTC),
        met_occasion=match_occasion(match),
        met_via="web",
    )
    page = html(anyone.get(record_url(team, inspection)))
    assert "data-met" in page and f"at match {match.label}" in page
    assert ">open</span>" not in page


# clause: IN-08.q30
def test_a_cleared_conditional_shows_the_pass_label_in_the_record_header(anyone, team, profile):
    from inspection.service import clear_open_conditional

    inspection, _ = _conditional_page(anyone, team)
    InspectionCondition.objects.create(inspection=inspection, text="Tape the handle")
    clear_open_conditional(inspection, user=UserFactory(), note="Fixed")
    page = html(anyone.get(record_url(team, inspection)))
    assert '<span class="pill ok">✓ Pass</span>' in page
    assert "Conditional (cleared)" not in page and "Conditional (open)" not in page
    assert "data-cleared" in page


# clause: IN-08.q30
def test_an_open_conditional_still_shows_conditional_in_the_record_header(anyone, team, profile):
    inspection, _ = _conditional_page(anyone, team)
    InspectionCondition.objects.create(inspection=inspection, text="Tape the handle")
    page = html(anyone.get(record_url(team, inspection)))
    assert '<span class="pill warn">Conditional (open)</span>' in page
    assert "✓ Pass" not in page
