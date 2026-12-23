"""Every supported checklist key must survive recording and measurement validation."""

import pytest
from django.urls import reverse

from core.tests.factories import TeamFactory
from inspection.models import ChecklistTemplate, Inspection, InspectionResult
from inspection.tests.editor import editor_data
from inspection.tests.factories import InspectionPointFactory, LeagueInspectionFactory, robot_url

pytestmark = pytest.mark.django_db
LONG_LABEL = "The robot has no sharp or dangerous external edges"


SWEEP = pytest.mark.sweep


@pytest.mark.parametrize(
    ("key_kind", "answered"),
    [
        pytest.param("short", False, marks=SWEEP),
        pytest.param("short", True, marks=SWEEP),
        ("long", True),
        ("duplicate", False),
    ],
)
def test_supported_item_key_records_with_blank_or_answered_value(
    host_client, tournament, league, key_kind, answered
):
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    checklist = ChecklistTemplate.objects.create(
        tournament=tournament, sport="soccer", name="Long item recording"
    )
    InspectionPointFactory(league=league, checklist=checklist)
    label = "Tape" if key_kind == "short" else LONG_LABEL
    for _ in range(2 if key_kind == "duplicate" else 1):
        response = host_client.post(
            reverse(
                "inspection:checklist_edit",
                kwargs={"slug": tournament.slug, "pk": checklist.pk},
            ),
            editor_data(checklist, add=[{"label": label, "kind": "bool"}]),
        )
        assert response.status_code == 302
    keys = list(checklist.items.values_list("key", flat=True))
    if key_kind != "short":
        assert all(len(key) > 40 for key in keys)
    if key_kind == "duplicate":
        assert keys[1] == keys[0] + "_2"
    team = TeamFactory(league=league)
    # Pass needs every item answered; a blank item is recorded with Fail.
    data = {"result": "pass" if answered else "fail", "notes": "Recording a supported custom item"}
    if answered:
        data.update({f"crit_{key}": "true" for key in keys})
    response = host_client.post(robot_url(team), data)
    assert response.status_code == 302, response.content
    inspection = Inspection.objects.get(robot__team=team)
    measurements = list(InspectionResult.objects.filter(inspection=inspection))
    assert {row.criterion_key for row in measurements} == set(keys)
    for row in measurements:
        # SQLite does not enforce varchar length, so validate the same persisted contract too.
        row.full_clean()
        assert row.value_bool is (True if answered else None)
    assert checklist.current_version().items[0]["key"] == keys[0]
