"""Frozen definitions compared with a checklist as it is now (screen H)."""

# ruff: noqa: F811 -- imported pytest fixtures are requested by name

import datetime

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory, TournamentFactory
from soccer.models import (
    Inspection,
    InspectionChecklist,
    InspectionChecklistItem,
    InspectionChecklistVersion,
    InspectionPoint,
    LeagueInspectionProfile,
)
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
# clause: IN-04.ro-7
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
    # IN-04.ro-7: today's record is read-only, so it offers the comparison like an earlier day's
    assert ">Compare with checklist</a>" in page
    # Without JavaScript the toggle is a plain link to the comparison (and its dropdown).
    assert f'href="?date={day}&amp;compare={record.pk}" data-compare-toggle' in page
    assert "Showing the record as recorded." in page
    assert '<th scope="col" data-comparison-cell hidden>In v2 today</th>' in page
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


def _recorded(client, team):
    assert client.post(robot_url(team), FULL_PASS).status_code == 302
    return Inspection.objects.get(robot__team=team)


def _spare(league, **kwargs):
    """A second checklist of the tournament: a heavier weight limit and one item of its own."""
    spare = InspectionChecklist.objects.create(
        tournament=league.tournament, name="Spare list", league_type=league.league_type, **kwargs
    )
    InspectionChecklistItem.objects.create(
        checklist=spare, key="weight_g", label="Weight", kind="number", unit="g", limit=900
    )
    InspectionChecklistItem.objects.create(
        checklist=spare, key="battery_label", label="Battery label readable", kind="bool"
    )
    return spare


def _compare(client, team, record, checklist=None):
    query = {"date": record.inspection_date.isoformat(), "compare": record.pk}
    if checklist is not None:
        query["checklist"] = checklist.pk
    response = client.get(robot_url(team), query)
    assert response.status_code == 200
    return response


# clause: IN-04.q36-1
def test_the_comparison_action_reads_compare_with_checklist(inspector_client, team, profile):
    record = _recorded(inspector_client, team)
    page = inspector_client.get(robot_url(team)).content.decode()
    assert 'data-compare-label="Compare with checklist">Compare with checklist</a>' in page
    listed = inspector_client.get(robot_url(team), {"new": 1}).content.decode()
    assert f'compare={record.pk}">Compare with checklist</a>' in listed
    for old in ("Compare with today", "Compare with the checklist today"):
        assert old not in page and old not in listed


# clause: IN-04.q36-2
def test_the_dropdown_offers_the_tournaments_checklists_and_reloads_on_change(
    inspector_client, team, profile, league
):
    record = _recorded(inspector_client, team)
    own = record.checklist_version.checklist
    spare = _spare(league)
    InspectionChecklist.objects.create(
        tournament=league.tournament, name="Gone list", league_type="soccer", archived=True
    )
    InspectionChecklist.objects.create(
        tournament=TournamentFactory(), name="Elsewhere list", league_type="soccer"
    )
    response = _compare(inspector_client, team, record)
    page = response.content.decode()
    assert [c.pk for c in response.context["compare_choices"]] == list(
        InspectionChecklist.objects.filter(tournament=league.tournament, archived=False)
        .order_by("league_type", "name")
        .values_list("pk", flat=True)
    )
    assert {own.pk, spare.pk} <= {c.pk for c in response.context["compare_choices"]}
    assert "Gone list" not in page and "Elsewhere list" not in page
    form = page[page.index('<form method="get" class="d-inline-block" data-auto-submit') :]
    form = form[: form.index("</form>")]
    assert "data-comparison-cell>" in form  # shown with the comparison
    assert f'name="date" value="{record.inspection_date.isoformat()}"' in form
    assert f'name="compare" value="{record.pk}"' in form and 'name="checklist"' in form
    assert "data-auto-submit-fallback>Apply</button>" in form  # works without JS
    chosen = _compare(inspector_client, team, record, spare).context["entries"][0]
    assert chosen["compare_checklist"] == spare and chosen["compare_open"]
    # an unknown or foreign checklist falls back to the record's own
    foreign = InspectionChecklist.objects.get(name="Elsewhere list")
    entry = _compare(inspector_client, team, record, foreign).context["entries"][0]
    assert entry["compare_checklist"] == own


# clause: IN-04.q36-3
def test_each_entry_names_the_leagues_and_when_they_use_it(inspector_client, team, profile, league):
    record = _recorded(inspector_client, team)
    own = record.checklist_version.checklist
    second = LeagueFactory(tournament=league.tournament, name="Second", order=league.order + 1)
    InspectionPoint.objects.create(
        league=second, name="Before each match", moment="before_each_match", checklist=own
    )
    InspectionPoint.objects.create(
        league=second, name="Check-in", moment="check_in", checklist=own, order=1
    )
    _spare(league)
    page = _compare(inspector_client, team, record).content.decode()
    assert (
        f">{own.name} · used in Infrared (every tournament day), "
        "Second (before each match, once)</option>"
    ) in page
    assert ">Spare list · not used</option>" in page


# clause: IN-04.q36-4
def test_the_records_own_checklist_is_preselected(inspector_client, team, profile, league):
    record = _recorded(inspector_client, team)
    own = record.checklist_version.checklist
    spare = _spare(league)
    response = _compare(inspector_client, team, record)
    page = response.content.decode()
    assert f'<option value="{own.pk}" selected>' in page
    assert f'<option value="{spare.pk}" selected>' not in page
    entry = response.context["entries"][0]
    assert entry["compare_checklist"] == own and not entry["compare_foreign"]
    same = _compare(inspector_client, team, record, own).context["entries"][0]
    assert [r["comparison"] for r in same["crit_rows"]] == [
        r["comparison"] for r in entry["crit_rows"]
    ]


# clause: IN-04.q36-5
def test_the_column_names_a_chosen_other_checklist(inspector_client, team, profile, league):
    record = _recorded(inspector_client, team)
    spare = _spare(league)
    page = _compare(inspector_client, team, record, spare).content.decode()
    assert '<th scope="col" data-comparison-cell>In Spare list v1</th>' in page
    assert "In v1 today" not in page
    own = _compare(inspector_client, team, record).content.decode()
    assert '<th scope="col" data-comparison-cell>In v1 today</th>' in own


# clause: IN-04.q36-6
def test_comparing_with_another_checklist_changes_nothing(inspector_client, team, profile, league):
    record = _recorded(inspector_client, team)
    spare = _spare(league)
    original = Inspection.objects.values().get(pk=record.pk)
    measurements = list(record.measurements.values())
    versions = list(InspectionChecklistVersion.objects.values())
    _compare(inspector_client, team, record, spare)
    assert Inspection.objects.values().get(pk=record.pk) == original
    assert list(record.measurements.values()) == measurements
    assert list(InspectionChecklistVersion.objects.values()) == versions
    assert not spare.versions.exists()  # comparing never mints a version


# clause: IN-04.q36-7
def test_rows_match_by_key_between_the_record_and_another_checklist(
    inspector_client, team, profile, league
):
    record = _recorded(inspector_client, team)
    spare = _spare(league)
    entry = _compare(inspector_client, team, record, spare).context["entries"][0]
    rows = {getattr(r["crit"], "key", None) or r["crit"]["key"]: r for r in entry["crit_rows"]}
    assert "limit 1500.0 → 900" in rows["weight_g"]["comparison"]  # same key: compared
    assert rows["weight_g"]["measurement"] is not None
    assert rows["battery_label"]["comparison"] == "added in v1, Battery label readable"
    assert rows["battery_label"]["not_recorded"] and rows["battery_label"]["comparison_only"]
    recorded = {m.criterion_key for m in record.measurements.all()} - {"weight_g"}
    assert recorded and all(rows[key]["comparison"] == "removed in v1" for key in recorded)
