"""Frozen definitions compared with the checklist today (screen H)."""

# ruff: noqa: F811 -- imported pytest fixtures are requested by name

import datetime

import pytest
from django.urls import reverse

from soccer.models import Inspection, InspectionChecklistItem, LeagueInspectionProfile
from soccer.tests.test_inspection_views import (  # noqa: F401
    FULL_PASS,
    inspector_client,
    league_url,
    profile,
    robot_url,
    team,
)

pytestmark = pytest.mark.django_db


# clause: IN-06.1
def test_legacy_items_without_profile(host_client, league):
    assert not LeagueInspectionProfile.objects.filter(league=league).exists()
    response = host_client.get(league_url("soccer:inspection_items", league))
    assert response.status_code == 302
    assert response.url == (
        reverse("tournament:setup_inspection", kwargs={"slug": league.tournament.slug})
        + f"#insp-{league.abbrev}"
    )
    assert host_client.get(response.url).status_code == 200


# clause: IN-04.4
# clause: TP-02.12
@pytest.mark.parametrize("past", [False, True])
def test_compare_definitions_preserves_record(inspector_client, team, profile, past):
    assert inspector_client.post(robot_url(team), FULL_PASS).status_code == 302
    record = Inspection.objects.get(robot__team=team)
    if past:
        record.inspection_date -= datetime.timedelta(days=1)
        record.save(update_fields=["inspection_date"])
    version = record.checklist_version
    checklist = version.checklist
    original = Inspection.objects.values().get(pk=record.pk)
    measurements = list(record.measurements.values())
    snapshot = list(version.items)
    weight = checklist.items.get(key="weight_g")
    weight.label = "Robot mass"
    weight.limit = 1400
    weight.save()
    removed = checklist.items.get(key="top_marker")
    removed.active = False
    removed.save()
    InspectionChecklistItem.objects.create(
        checklist=checklist, key="battery_label", label="Battery label readable", kind="bool"
    )
    day = record.inspection_date.isoformat()
    initial = inspector_client.get(robot_url(team), {"date": day})
    assert initial.status_code == 200
    page = initial.content.decode()
    if past:
        assert "Compare with the checklist today (v2)" in page
        assert "Showing the record as recorded." in page
        assert '<th scope="col" data-comparison-cell hidden>In v2 today</th>' in page
    else:
        assert f"compare={record.pk}" in page
        assert "Compare with today" in page
    response = inspector_client.get(robot_url(team), {"date": day, "compare": record.pk})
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
    rows = response.context["entries"][0]["crit_rows"]
    weight_row = next(row for row in rows if getattr(row["crit"], "key", None) == "weight_g")
    assert weight_row["crit"].label == next(
        item["label"] for item in snapshot if item["key"] == "weight_g"
    )
    assert weight_row["crit"].limit == 1500
    assert weight_row["measurement"].passed is True
    assert Inspection.objects.values().get(pk=record.pk) == original
    assert list(record.measurements.values()) == measurements
    version.refresh_from_db()
    assert version.items == snapshot
    assert checklist.versions.count() == 1  # comparison must not create today's version
    assert "inspection_comparison.js" in page


def test_comparison_can_be_hidden_without_losing_history(inspector_client, team, profile):
    inspector_client.post(robot_url(team), FULL_PASS)
    record = Inspection.objects.get(robot__team=team)
    record.inspection_date -= datetime.timedelta(days=1)
    record.save(update_fields=["inspection_date"])
    response = inspector_client.get(robot_url(team), {"date": record.inspection_date.isoformat()})
    assert "Showing the record as recorded." in response.content.decode()
    assert "Hide the comparison" not in response.content.decode()
