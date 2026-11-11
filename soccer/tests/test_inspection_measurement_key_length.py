"""Every supported checklist key must survive recording and measurement validation."""

import pytest

from core.tests.factories import TeamFactory
from soccer.models import Inspection, InspectionChecklist, InspectionMeasurement
from soccer.tests.factories import InspectionPointFactory, LeagueInspectionProfileFactory
from soccer.tests.test_inspection_checklists_pages import u
from soccer.tests.test_inspection_views import robot_url

pytestmark = pytest.mark.django_db
LONG_LABEL = "The robot has no sharp or dangerous external edges"


@pytest.mark.parametrize("key_kind", ["short", "long", "duplicate", "existing64"])
@pytest.mark.parametrize("answered", [False, True])
def test_supported_item_key_records_with_blank_or_answered_value(
    host_client, tournament, league, key_kind, answered
):
    LeagueInspectionProfileFactory(league=league, mode=None, robots_per_team=1)
    checklist = InspectionChecklist.objects.create(
        tournament=tournament, league_type="soccer", name="Long item recording"
    )
    InspectionPointFactory(league=league, checklist=checklist)
    if key_kind == "existing64":
        checklist.items.create(key="x" * 64, label="Existing supported key", kind="bool")
    else:
        label = "Tape" if key_kind == "short" else LONG_LABEL
        for _ in range(2 if key_kind == "duplicate" else 1):
            response = host_client.post(
                u("inspection_checklist_edit", tournament, pk=checklist.pk),
                {"action": "add_item", "label": label, "kind": "bool"},
            )
            assert response.status_code == 302
    keys = list(checklist.items.values_list("key", flat=True))
    if key_kind != "short":
        assert all(len(key) > 40 for key in keys)
    if key_kind == "duplicate":
        assert keys[1] == keys[0] + "_2"
    team = TeamFactory(league=league)
    data = {"result": "pass", "notes": "Recording a supported custom item"}
    if answered:
        data.update({f"crit_{key}": "true" for key in keys})
    response = host_client.post(robot_url(team), data)
    assert response.status_code == 302, response.content
    inspection = Inspection.objects.get(robot__team=team)
    measurements = list(InspectionMeasurement.objects.filter(inspection=inspection))
    assert {row.criterion_key for row in measurements} == set(keys)
    for row in measurements:
        # SQLite does not enforce varchar length, so validate the same persisted contract too.
        row.full_clean()
        assert row.value_bool is (True if answered else None)
    assert checklist.current_version().items[0]["key"] == keys[0]
