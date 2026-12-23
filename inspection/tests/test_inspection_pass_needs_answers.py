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

pytestmark = [pytest.mark.django_db, pytest.mark.sweep]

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
# clause: IN-04.q40-2
# clause: IN-04.q40-3
# clause: IN-04.q40-4
@pytest.mark.sweep
def test_pass_needs_every_item_answered_and_fail_or_conditional_do_not(
    inspector_client, league, profile, tournament
):
    """Slow on purpose: one league and login serve every case, each on a team of its own."""
    # An unanswered yes/no, choice or number item refuses Pass; answered, it records Pass.
    for category, key in (
        ("infrared", "top_marker"),  # yes/no
        ("infrared", "kicker_compliant"),  # choice
        ("infrared", "weight_g"),  # number
        ("entry_sk", "battery_v"),  # battery
    ):
        if category == "entry_sk":
            league = LeagueFactory(tournament=tournament, abbrev="SK")
            LeagueInspectionFactory(league=league, category=category, robots_per_team=1)
        team = TeamFactory(league=league)
        body = {**without(passing_answers(category), f"crit_{key}"), "result": "pass"}
        resp = inspector_client.post(robot_url(team), body)
        assert resp.status_code == 400, key
        assert form_errors(resp) == [needs_answers(label(category, key))], key
        assert escape(needs_answers(label(category, key))) in resp.content.decode()
        assert not Inspection.objects.filter(robot__team=team).exists()
        # The same answers with the item answered are recorded as Pass.
        full = {**passing_answers(category), "result": "pass"}
        assert inspector_client.post(robot_url(team), full).status_code == 302
        assert Inspection.objects.get(robot__team=team).result == "pass"

    # The error names the first five unanswered items, then how many more.
    team = TeamFactory(league=profile.league)
    resp = inspector_client.post(robot_url(team), {"result": "pass"})
    assert resp.status_code == 400
    labels = [c.label for c in filter(None, criteria_for("infrared"))]
    assert len(labels) == 10
    assert form_errors(resp) == [needs_answers(*labels[:5], more=5)]
    assert not Inspection.objects.filter(robot__team=team).exists()
    two = without(FULL_PASS, "crit_handle", "crit_colors_ok")
    resp = inspector_client.post(robot_url(team), two)
    assert form_errors(resp) == [
        needs_answers(label("infrared", "handle"), label("infrared", "colors_ok"))
    ]

    # A failing item wins over unanswered items.
    body = {**without(FULL_PASS, "crit_handle"), "crit_weight_g": "2000"}
    resp = inspector_client.post(robot_url(team), body)
    assert resp.status_code == 400
    assert form_errors(resp) == [
        "Result 'Pass' contradicts the failing measurement 'Weight (max)'. " + CLOSING
    ]
    assert not Inspection.objects.filter(robot__team=team).exists()

    # Fail and Conditional stay possible with unanswered items.
    for result in ("fail", "conditional"):
        team = TeamFactory(league=profile.league)
        body = {"crit_weight_g": "1300", "result": result, "conditions": "Show the handle"}
        assert inspector_client.post(robot_url(team), body).status_code == 302
        inspection = Inspection.objects.get(robot__team=team)
        assert inspection.result == result
        assert inspection.results.get(criterion_key="handle").passed is None


# clause: IN-04.q40-5
# clause: IN-04.q40-6
def test_notices_and_switched_off_items_need_no_answer_and_rescue_follows_the_rule(
    inspector_client, client_for, league, tournament
):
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

    # The rule holds for a rescue league and the team page post.
    host_client = client_for("host")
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
    assert not Inspection.objects.filter(robot__team=team).exists()
    assert host_client.post(url, {**body, "result": "fail"}).status_code == 302
    assert Inspection.objects.get(robot__team=team).result == "fail"
