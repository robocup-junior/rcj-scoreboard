"""Result Pass needs every checklist item answered."""

import pytest
from django.utils.html import escape

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.models import ChecklistItem, Inspection, InspectionPoint
from inspection.nav import team_url
from inspection.tests.factories import (
    FULL_PASS,
    ChecklistTemplateFactory,
    LeagueInspectionFactory,
    criteria_for,
    passing_answers,
    robot_url,
)

pytestmark = pytest.mark.django_db

CLOSING = "Record Fail, or Conditional for an explicit override."


def needs_answers(*labels, more=0):
    listed = ", ".join(labels) + (f" and {more} more" if more else "")
    return f"Result 'Pass' needs every item answered. Not answered: {listed}. {CLOSING}"


def form_errors(resp):
    """The errors of the whole form (not of one field), as the page lists them."""
    return list(resp.context["form"].non_field_errors())


def label(category, key):
    return next(c.label for c in filter(None, criteria_for(category)) if c.key == key)


def without(data, *keys):
    return {k: v for k, v in data.items() if k not in keys}


# clause: IN-04.q40-1
@pytest.mark.parametrize(
    "category, key",
    [
        ("infrared", "top_marker"),  # yes/no
        ("infrared", "kicker_compliant"),  # choice
        ("infrared", "weight_g"),  # number
        ("entry_sk", "battery_v"),  # battery
    ],
)
def test_pass_is_refused_while_an_item_is_unanswered(inspector_client, league, category, key):
    LeagueInspectionFactory(league=league, category=category, robots_per_team=1)
    team = TeamFactory(league=league)
    body = {**without(passing_answers(category), f"crit_{key}"), "result": "pass"}
    resp = inspector_client.post(robot_url(team), body)
    assert resp.status_code == 400
    assert form_errors(resp) == [needs_answers(label(category, key))]
    assert escape(needs_answers(label(category, key))) in resp.content.decode()
    assert not Inspection.objects.exists()
    # The same answers with the item answered are recorded as Pass.
    full = {**passing_answers(category), "result": "pass"}
    assert inspector_client.post(robot_url(team), full).status_code == 302
    assert Inspection.objects.get().result == "pass"


# clause: IN-04.q40-2
def test_the_error_names_the_first_five_unanswered_items_then_how_many_more(
    inspector_client, profile, team
):
    resp = inspector_client.post(robot_url(team), {"result": "pass"})
    assert resp.status_code == 400
    labels = [c.label for c in filter(None, criteria_for("infrared"))]
    assert len(labels) == 10
    assert form_errors(resp) == [needs_answers(*labels[:5], more=5)]
    assert not Inspection.objects.exists()

    two = without(FULL_PASS, "crit_handle", "crit_colors_ok")
    resp = inspector_client.post(robot_url(team), two)
    assert form_errors(resp) == [
        needs_answers(label("infrared", "handle"), label("infrared", "colors_ok"))
    ]


# clause: IN-04.q40-3
def test_a_failing_item_wins_over_unanswered_items(inspector_client, profile, team):
    body = {**without(FULL_PASS, "crit_handle"), "crit_weight_g": "2000"}
    resp = inspector_client.post(robot_url(team), body)
    assert resp.status_code == 400
    assert form_errors(resp) == [
        "Result 'Pass' contradicts the failing measurement 'Weight (max)'. " + CLOSING
    ]
    assert not Inspection.objects.exists()


# clause: IN-04.q40-4
@pytest.mark.parametrize("result", ["fail", "conditional"])
def test_fail_and_conditional_stay_possible_with_unanswered_items(
    inspector_client, profile, team, result
):
    body = {"crit_weight_g": "1300", "result": result, "conditions": "Show the handle"}
    assert inspector_client.post(robot_url(team), body).status_code == 302
    inspection = Inspection.objects.get()
    assert inspection.result == result
    assert inspection.results.get(criterion_key="handle").passed is None


# clause: IN-04.q40-5
def test_notices_and_switched_off_items_need_no_answer(inspector_client, league):
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    checklist = ChecklistTemplateFactory(tournament=league.tournament, sport="soccer")
    for position, (key, kind, active) in enumerate(
        [("read_me", "notice", True), ("old_check", "bool", False), ("handle", "bool", True)]
    ):
        ChecklistItem.objects.create(
            checklist=checklist,
            key=key,
            label=key,
            kind=kind,
            position=position,
            active=active,
        )
    InspectionPoint.objects.create(
        league=league, name="Check-in", moment="once", checklist=checklist
    )
    team = TeamFactory(league=league)
    body = {"crit_handle": "true", "result": "pass"}
    assert inspector_client.post(robot_url(team), body).status_code == 302
    assert Inspection.objects.get().result == "pass"


# IN-034: the league's inspection setup lists the items switched off for that league only.
def test_an_item_switched_off_for_the_league_is_not_asked(inspector_client, profile, team):
    profile.switched_off = ["handle"]
    profile.save()
    resp = inspector_client.post(robot_url(team), {"result": "pass"})
    labels = [c.label for c in filter(None, criteria_for("infrared")) if c.key != "handle"]
    assert form_errors(resp) == [needs_answers(*labels[:5], more=len(labels) - 5)]
    page = resp.content.decode()
    assert 'data-key="handle"' not in page and "data-league-off" in page
    body = without(FULL_PASS, "crit_handle")
    assert inspector_client.post(robot_url(team), body).status_code == 302
    assert Inspection.objects.get().result == "pass"


# clause: IN-04.q40-6
def test_the_rule_holds_for_a_rescue_league_and_the_team_page_post(host_client, tournament):
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    LeagueInspectionFactory(league=rescue, category="rescue_line", robots_per_team=1)
    team = TeamFactory(league=rescue)
    point = InspectionPoint.objects.get(league=rescue)
    url = team_url(tournament.slug, team)
    answers = passing_answers("rescue_line")
    body = {**without(answers, "crit_start_switch"), "robot": 1, "point": point.pk}
    resp = host_client.post(url, {**body, "result": "pass"})
    assert resp.status_code == 400
    assert form_errors(resp) == [needs_answers(label("rescue_line", "start_switch"))]
    assert not Inspection.objects.exists()
    assert host_client.post(url, {**body, "result": "fail"}).status_code == 302
    assert Inspection.objects.get().result == "fail"
