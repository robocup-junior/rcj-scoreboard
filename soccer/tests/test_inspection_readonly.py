"""A recorded inspection is never changed afterwards; a new inspection starts empty (IN-04.ro-*)."""

import datetime as dt
import re

import pytest
from auditlog.models import LogEntry
from django.contrib import admin
from django.urls import reverse

from core.tests.factories import UserFactory
from inspection.models import (
    Inspection,
    InspectionCondition,
    InspectionResult,
)
from inspection.tests.factories import (
    FULL_PASS,
    InspectionFactory,
    LeagueInspectionFactory,
    RobotFactory,
    html,
    passing_answers,
    robot_url,
)
from soccer.inspection_gate import KIND
from soccer.models import Match
from soccer.tests.facets import cases, facet
from soccer.tests.factories import MatchFactory
from tests.audit_guard import unlogged_writes
from tests.helpers import give_permission, pick_rows, picked

pytestmark = pytest.mark.django_db

FAIL_BODY = {**FULL_PASS, "result": "fail", "crit_handle": "false", "notes": "bent handle"}
CONDITIONAL_BODY = {**FULL_PASS, "result": "conditional", "conditions": "Tape the handle"}


def client_as(client, tournament, role):
    user = UserFactory(is_superuser=role == "superuser")
    if role not in ("superuser",):
        give_permission(user, tournament, role)
    client.force_login(user)
    return client


@pytest.fixture
def anyone(client, tournament):
    """Any signed-in role sees the same read-only page; the inspector stands for them."""
    return client_as(client, tournament, "soccer.inspector")


@pytest.fixture
def inspector(client, tournament):
    return client_as(client, tournament, "soccer.inspector")


def record_url(team, inspection, **query):
    """The read-only page of a recorded inspection."""
    return robot_url(team, inspection=inspection.pk, **query)


# clause: IN-04.ro-1
def facet_a_recorded_inspection_is_shown_read_only_to_everyone(anyone, team, profile):
    inspection = InspectionFactory(robot=RobotFactory(team=team, number=1), notes="looks fine")
    page = html(anyone.get(record_url(team, inspection)))
    assert "looks fine" in page
    assert 'id="insp-form"' not in page and 'name="result"' not in page
    assert ">New inspection</a>" not in page
    assert page.rindex("Back to team") > page.rindex("looks fine")


# clause: IN-04.ro-1
def facet_todays_record_is_marked_today_and_an_earlier_day_cannot_start_a_new_inspection(
    anyone, tournament, team, profile
):
    from inspection.service import tournament_today

    today = tournament_today(tournament)
    day = today - dt.timedelta(days=1)
    robot = RobotFactory(team=team, number=1)
    todays = InspectionFactory(robot=robot, inspection_date=today)
    earlier = InspectionFactory(robot=robot, inspection_date=day)
    resp = anyone.get(robot_url(team))
    assert [h["today"] for h in resp.context["sections"][0]["history"]] == [True, False]
    assert 'id="insp-form"' not in html(resp)
    assert "data-today" in html(anyone.get(record_url(team, todays)))  # clause: IN-061
    page = html(anyone.get(record_url(team, earlier)))
    assert 'id="insp-form"' not in page and ">New inspection</a>" not in page
    assert "data-today" not in page


# clause: IN-04.ro-4
def facet_a_new_inspection_opens_empty_and_replaces_the_record(inspector, team, profile):
    assert inspector.post(robot_url(team), CONDITIONAL_BODY).status_code == 302
    record = Inspection.objects.get()
    page = html(inspector.get(robot_url(team, new=1)))
    assert 'id="insp-form"' in page
    form = page.split('id="insp-form"')[1].split("</form>")[0]
    assert "Tape the handle" not in form and "1490" not in form
    # The voltage field's own input: a bare 'value="12"' also matches a pk, as of the point.
    voltage = re.search(r'<input[^>]*name="crit_voltage_v"[^>]*>', form)
    assert voltage and 'value="12"' not in voltage[0]
    assert 'name="result"' in page and not re.search(
        r'value="[^"]+"[^>]* checked', form
    )  # the result pick list sits in the bar
    assert pick_rows(page, "result") and picked(page, "result") is None  # nothing picked yet
    # Saving replaces the current record; one record per robot and day stays.
    assert inspector.post(robot_url(team), FAIL_BODY).status_code == 302
    record.refresh_from_db()
    assert Inspection.objects.count() == 1
    assert (record.result, record.notes) == ("fail", "bent handle")
    assert not record.current_conditions().exists()  # nothing carried over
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
def facet_a_new_inspection_for_the_same_match(inspector, team, stage):
    match = _every_game_match(team, stage)
    key = KIND.key(match)
    body = {**FULL_PASS, "occasion": key}
    assert inspector.post(robot_url(team), body).status_code == 302
    record = Inspection.objects.get()
    shown = html(inspector.get(record_url(team, record)))
    assert 'id="insp-form"' not in shown
    fresh = html(inspector.get(robot_url(team, new=1, occasion=key)))
    assert 'id="insp-form"' in fresh and f'name="occasion" value="{key}"' in fresh
    assert inspector.post(robot_url(team), {**body, "result": "fail"}).status_code == 302
    assert Inspection.objects.get(occasion=key).result == "fail"


# clause: IN-092
def facet_a_condition_replaced_on_a_later_day_keeps_its_own_date(inspector, team, stage):
    match = _every_game_match(team, stage)
    body = {**CONDITIONAL_BODY, "occasion": KIND.key(match)}
    assert inspector.post(robot_url(team), body).status_code == 302
    record = Inspection.objects.get()
    condition = record.conditions.get()
    # Recorded the day before; the same match's record is saved again today.
    yesterday = record.inspection_date - dt.timedelta(days=1)
    with unlogged_writes("test data: the record and its condition are moved to yesterday"):
        Inspection.objects.filter(pk=record.pk).update(inspection_date=yesterday)
        InspectionCondition.objects.filter(pk=condition.pk).update(
            created_at=condition.created_at - dt.timedelta(days=1)
        )
    assert inspector.post(robot_url(team), {**body, "conditions": "Re-weigh"}).status_code == 302
    page = html(inspector.get(robot_url(team)))
    shown = re.search(
        rf'data-past-condition="{condition.pk}"[^>]*><span class="muted">([^<]+)</span>', page
    )
    assert shown[1] == f"{yesterday.day} {yesterday:%b}"


# clause: IN-04.ro-1
def facet_a_match_record_of_an_earlier_day_is_shown_read_only(inspector, tournament, team, stage):
    from inspection.service import tournament_today

    match = _every_game_match(team, stage)
    yesterday = tournament_today(tournament) - dt.timedelta(days=1)
    record = InspectionFactory(
        robot=RobotFactory(team=team, number=1),
        occasion=KIND.key(match),
        inspection_date=yesterday,
        notes="checked the evening before",
    )
    shown = html(inspector.get(record_url(team, record)))
    assert 'id="insp-form"' not in shown
    assert "checked the evening before" in shown and f"Before match {match.label}" in shown


def facet_an_identical_new_inspection_is_still_in_the_audit_log(inspector, team, league):
    # The same inspector records the same answers and result twice. Nothing but the time
    # differs, and the second inspection must still leave an entry.
    LeagueInspectionFactory(league=league, category="rescue_line", robots_per_team=1)
    body = {**passing_answers("rescue_line"), "result": "pass"}
    assert inspector.post(robot_url(team), body).status_code == 302
    assert inspector.post(robot_url(team), body).status_code == 302
    record = Inspection.objects.get()
    entries = LogEntry.objects.get_for_object(record)
    assert [e.action for e in entries.order_by("pk")] == [
        LogEntry.Action.CREATE,
        LogEntry.Action.UPDATE,
    ]


# clause: IN-04.ro-5
def facet_only_the_current_record_counts(inspector, team, stage, profile):
    match = MatchFactory(stage=stage, home_team=team)

    def needs():
        match_obj = Match.objects.select_related(
            "stage__league__tournament", "home_team", "away_team"
        ).get(pk=match.pk)
        return [str(n) for n in KIND.clearances([match_obj])[(match.pk, "home")].robots[0].needs]

    assert inspector.post(robot_url(team), FAIL_BODY).status_code == 302
    assert "failed" in needs()
    assert inspector.post(robot_url(team), FULL_PASS).status_code == 302
    assert needs() == []  # a new Pass after a Fail makes the robot ready
    assert inspector.post(robot_url(team), FAIL_BODY).status_code == 302
    assert "failed" in needs()  # a new Fail after a Pass blocks it


# clause: IN-04.ro-6
def facet_clearing_a_conditional_keeps_its_result_and_answers(host_client, team, profile):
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
def facet_a_condition_confirmed_at_the_match_keeps_result_and_answers(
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
    assert condition.met_at is not None and condition.met_occasion == KIND.key(match)
    assert record.result == "conditional"
    assert list(record.results.order_by("criterion_key").values()) == answers


# clause: IN-04.ro-7
def facet_compare_works_on_the_current_record(inspector, team, profile):
    inspector.post(robot_url(team), FULL_PASS)
    record = Inspection.objects.get()
    page = html(inspector.get(record_url(team, record, compare=record.pk)))
    assert "Hide the comparison" in page and "data-comparison-cell" in page


# clause: IN-04.ro-8
def facet_django_admin_shows_inspection_records_view_only(rf):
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
def facet_admin_cannot_change_or_delete_an_inspection_over_http(client, team, profile):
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


# clause: IN-04.ro-10
def facet_removing_a_team_marks_its_inspection_entry(host_client, team, profile):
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
def facet_a_plain_save_leaves_no_removal_marker(inspector, team, profile):
    inspector.post(robot_url(team), FULL_PASS)
    inspector.post(robot_url(team), FAIL_BODY)
    assert not any("removed_with" in (e.additional_data or {}) for e in LogEntry.objects.all())


def _conditional_page(client, team, **kw):
    inspection = InspectionFactory(
        robot=RobotFactory(team=team, number=1), result=Inspection.Result.CONDITIONAL, **kw
    )
    return inspection, client


# clause: IN-04.ro-6
def facet_the_read_only_page_renders_an_open_cleared_or_match_met_condition(
    inspector, team, profile, stage, state
):
    from inspection.service import clear_open_conditional

    inspection, _ = _conditional_page(inspector, team)
    condition = InspectionCondition.objects.create(inspection=inspection, text="Tape the handle")
    match = MatchFactory(stage=stage)
    if state == "cleared":
        clearer = UserFactory(first_name="Cora", last_name="Mittee")
        clear_open_conditional(inspection, user=clearer, note="Fixed in the pit")
    elif state == "met_at_match":
        condition.met_at = dt.datetime.now(dt.UTC)
        condition.met_occasion = KIND.key(match)
        condition.met_via = "web"
        condition.save()
    page = html(inspector.get(record_url(team, inspection)))
    assert "Tape the handle" in page
    if state == "open":
        assert ">open</span>" in page
        assert "data-met" not in page and "data-cleared" not in page
        assert "Conditional (open)" in page and "✓ Pass" not in page
    elif state == "cleared":
        assert "data-cleared" in page and ">open</span>" not in page
        assert re.search(r"cleared by Cora Mittee, \d{1,2} \w{3} \d\d:\d\d", page)
        assert "Fixed in the pit" in page
    else:
        assert "data-met" in page and f"at match {match.label}" in page
        assert ">open</span>" not in page


@pytest.mark.django_db
def test_scenarios(request):
    """Facets of one world: each block runs in a rolled-back savepoint, so the per-test cost is paid once."""
    with facet(request) as get:  # a_recorded_inspection_is_shown_read_only_to_everyone
        facet_a_recorded_inspection_is_shown_read_only_to_everyone(
            anyone=get("anyone"), team=get("team"), profile=get("profile")
        )
    with facet(
        request
    ) as get:  # todays_record_is_marked_today_and_an_earlier_day_cannot_start_a_new_inspection
        facet_todays_record_is_marked_today_and_an_earlier_day_cannot_start_a_new_inspection(
            anyone=get("anyone"),
            tournament=get("tournament"),
            team=get("team"),
            profile=get("profile"),
        )
    with facet(request) as get:  # a_new_inspection_opens_empty_and_replaces_the_record
        facet_a_new_inspection_opens_empty_and_replaces_the_record(
            inspector=get("inspector"), team=get("team"), profile=get("profile")
        )
    with facet(request) as get:  # a_new_inspection_for_the_same_match
        facet_a_new_inspection_for_the_same_match(
            inspector=get("inspector"), team=get("team"), stage=get("stage")
        )
    with facet(request) as get:  # a_condition_replaced_on_a_later_day_keeps_its_own_date
        facet_a_condition_replaced_on_a_later_day_keeps_its_own_date(
            inspector=get("inspector"), team=get("team"), stage=get("stage")
        )
    with facet(request) as get:  # a_match_record_of_an_earlier_day_is_shown_read_only
        facet_a_match_record_of_an_earlier_day_is_shown_read_only(
            inspector=get("inspector"),
            tournament=get("tournament"),
            team=get("team"),
            stage=get("stage"),
        )
    with facet(request) as get:  # an_identical_new_inspection_is_still_in_the_audit_log
        facet_an_identical_new_inspection_is_still_in_the_audit_log(
            inspector=get("inspector"), team=get("team"), league=get("league")
        )
    with facet(request) as get:  # only_the_current_record_counts
        facet_only_the_current_record_counts(
            inspector=get("inspector"), team=get("team"), stage=get("stage"), profile=get("profile")
        )
    with facet(request) as get:  # clearing_a_conditional_keeps_its_result_and_answers
        facet_clearing_a_conditional_keeps_its_result_and_answers(
            host_client=get("host_client"), team=get("team"), profile=get("profile")
        )
    with facet(request) as get:  # a_condition_confirmed_at_the_match_keeps_result_and_answers
        facet_a_condition_confirmed_at_the_match_keeps_result_and_answers(
            host_client=get("host_client"),
            team=get("team"),
            stage=get("stage"),
            profile=get("profile"),
        )
    with facet(request) as get:  # compare_works_on_the_current_record
        facet_compare_works_on_the_current_record(
            inspector=get("inspector"), team=get("team"), profile=get("profile")
        )
    with facet(request) as get:  # django_admin_shows_inspection_records_view_only
        facet_django_admin_shows_inspection_records_view_only(rf=get("rf"))
    with facet(request) as get:  # admin_cannot_change_or_delete_an_inspection_over_http
        facet_admin_cannot_change_or_delete_an_inspection_over_http(
            client=get("client"), team=get("team"), profile=get("profile")
        )
    with facet(request) as get:  # removing_a_team_marks_its_inspection_entry
        facet_removing_a_team_marks_its_inspection_entry(
            host_client=get("host_client"), team=get("team"), profile=get("profile")
        )
    with facet(request) as get:  # a_plain_save_leaves_no_removal_marker
        facet_a_plain_save_leaves_no_removal_marker(
            inspector=get("inspector"), team=get("team"), profile=get("profile")
        )
    for p0 in cases("state", ["open", "cleared", "met_at_match"]):
        with facet(
            request
        ) as get:  # the_read_only_page_renders_an_open_cleared_or_match_met_condition
            facet_the_read_only_page_renders_an_open_cleared_or_match_met_condition(
                inspector=get("inspector"),
                team=get("team"),
                profile=get("profile"),
                stage=get("stage"),
                **p0,
            )
