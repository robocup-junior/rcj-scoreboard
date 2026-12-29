"""Frozen definitions compared with a checklist as it is now (screen H)."""

import datetime

import pytest

from inspection.models import (
    ChecklistItem,
    Inspection,
)
from inspection.tests.factories import FULL_PASS, robot_url

pytestmark = pytest.mark.django_db


# clause: IN-04.4
# clause: TP-02.12
# clause: IN-04.ro-7
def test_compare_definitions_preserves_record(inspector_client, team, profile):
    assert inspector_client.post(robot_url(team), FULL_PASS).status_code == 302
    record = Inspection.objects.get(robot__team=team)
    version = record.checklist_version
    checklist = version.checklist
    original = Inspection.objects.values().get(pk=record.pk)
    measurements = list(record.results.values())
    snapshot = list(version.items)
    weight = checklist.items.get(key="weight_g")
    weight.label = "Robot mass"
    weight.limit = 1400
    weight.save()
    removed = checklist.items.get(key="top_marker")
    removed.active = False
    removed.save()
    ChecklistItem.objects.create(
        checklist=checklist, key="battery_label", label="Battery label readable", kind="bool"
    )
    initial = inspector_client.get(robot_url(team, inspection=record.pk))
    assert initial.status_code == 200
    page = initial.content.decode()
    # IN-04.ro-7: today's record is read-only, so it offers the comparison like an earlier day's
    assert ">Compare with checklist</a>" in page
    # Without JavaScript the toggle is a plain link to the comparison (and its dropdown).
    assert (
        f'{robot_url(team, inspection=record.pk).replace("&", "&amp;")}&amp;compare={record.pk}" data-compare-toggle'
        in page
    )
    assert "Showing the record as recorded." in page
    assert '<th scope="col" data-comparison-cell hidden>In v2 today</th>' in page
    response = inspector_client.get(robot_url(team, inspection=record.pk, compare=record.pk))
    assert response.status_code == 200
    page = response.content.decode()
    assert "upcoming (not yet recorded)" not in page
    assert "Hide the comparison" in page
    assert "The record columns did not change." in page
    assert "In v2 today" in page
    assert "data-comparison-cell hidden" not in page
    assert "Robot mass" in page
    assert "limit 1500.0 → 1400" in page
    assert "unchanged" in page
    assert "removed in v2" in page
    assert "added in v2" in page
    assert "not on this record" in page
    rows = response.context["entry"]["crit_rows"]
    weight_row = next(row for row in rows if getattr(row["crit"], "key", None) == "weight_g")
    assert weight_row["crit"].label == next(
        item["label"] for item in snapshot if item["key"] == "weight_g"
    )
    assert weight_row["crit"].limit == 1500
    assert weight_row["result"].passed is True
    assert Inspection.objects.values().get(pk=record.pk) == original
    assert list(record.results.values()) == measurements
    version.refresh_from_db()
    assert version.items == snapshot
    assert checklist.versions.count() == 1  # comparison must not create today's version

    # Without a comparison to hide, an earlier day's record shows as recorded.
    record.inspection_date -= datetime.timedelta(days=1)
    record.save(update_fields=["inspection_date"])
    page = inspector_client.get(robot_url(team, inspection=record.pk)).content.decode()
    assert "Showing the record as recorded." in page
    assert "Hide the comparison" not in page


# clause: IN-04.q36-2
# clause: IN-04.q36-3
# clause: IN-04.q36-4
# clause: IN-04.q36-5
# clause: IN-04.q36-6
# clause: IN-04.q36-7
