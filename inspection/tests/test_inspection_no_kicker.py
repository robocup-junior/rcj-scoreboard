"""A robot without a kicker gets "Pass" with its kicker boost voltage recorded as 0.

The Soccer Entry Infrared checklist asks for the kicker boost voltage and whether the kicker
passes the field test ("No kicker" is a passing answer). The boost voltage is still an item to
answer: the inspector types 0 for a robot without a kicker.
"""

import pytest

from core.tests.factories import TeamFactory
from inspection.models import Inspection
from inspection.tests.factories import (
    LeagueInspectionFactory,
    criteria_for,
    passing_answers,
    robot_url,
)

pytestmark = pytest.mark.django_db

CATEGORY = "entry_ir"


def boost_label():
    return next(c.label for c in filter(None, criteria_for(CATEGORY)) if c.key == "voltage_v")


def no_kicker_body(boost):
    """Every item answered and passing, the kicker item "No kicker", the boost voltage
    ``boost`` (``None``: left blank)."""
    body = {**passing_answers(CATEGORY), "crit_kicker_compliant": "none", "result": "pass"}
    if boost is None:
        body.pop("crit_voltage_v")
    else:
        body["crit_voltage_v"] = boost
    return body


@pytest.fixture
def team(league):
    LeagueInspectionFactory(league=league, category=CATEGORY, robots_per_team=1)
    return TeamFactory(league=league)


# clause: IN-04.q57-1
def test_no_kicker_with_boost_voltage_zero_is_recorded_as_pass(inspector_client, team):
    resp = inspector_client.post(robot_url(team), no_kicker_body("0"))
    assert resp.status_code == 302
    inspection = Inspection.objects.get()
    assert inspection.result == "pass"
    boost = inspection.results.get(criterion_key="voltage_v")
    assert (boost.value_number, boost.passed) == (0, True)
    kicker = inspection.results.get(criterion_key="kicker_compliant")
    assert (kicker.value_choice, kicker.passed) == ("none", True)


# clause: IN-04.q57-2
def test_no_kicker_with_boost_voltage_blank_is_refused_naming_that_item(inspector_client, team):
    resp = inspector_client.post(robot_url(team), no_kicker_body(None))
    assert resp.status_code == 400
    assert list(resp.context["form"].non_field_errors()) == [
        f"Result 'Pass' needs every item answered. Not answered: {boost_label()}. "
        "Record Fail, or Conditional for an explicit override."
    ]
    assert not Inspection.objects.exists()
