"""Checklist management (W3-C2): list, create, copy, edit items, assign, delete, versions."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.factories import LeagueFactory, TeamFactory
from inspection.checklists import seed_checklist
from inspection.library import import_bundled
from inspection.models import ChecklistTemplate, Inspection, InspectionPoint
from inspection.tests.editor import editor_data
from inspection.tests.factories import (
    InspectionPointFactory,
    LeagueInspectionFactory,
    plain_checklist,
)
from soccer.tests.test_inspection_views import FULL_PASS, robot_url

pytestmark = pytest.mark.django_db


def u(name, tournament, **kw):
    return reverse(
        f"inspection:{name.removeprefix('inspection_')}", kwargs={"slug": tournament.slug, **kw}
    )


def test_list_shows_checklists_with_their_users(host_client, tournament, league):
    LeagueInspectionFactory(league=league)
    seed_checklist(tournament, "rescue_line", "Rescue Line checklist")
    page = host_client.get(u("inspection_checklists", tournament)).content.decode()
    assert "New checklist" in page and "Assign" in page
    assert "Rescue Line checklist" in page and "Soccer Infrared" in page
    assert ">IR<" in page and "no league" in page


def test_list_post_without_a_name_writes_nothing(host_client, tournament):
    before = ChecklistTemplate.objects.count()
    response = host_client.post(u("inspection_checklists", tournament), {})
    assert response.status_code == 302
    assert ChecklistTemplate.objects.count() == before


@pytest.mark.parametrize("kind", ["library", "copy", "blank"])
def test_create_three_ways(host_client, tournament, kind):
    import_bundled()
    src = seed_checklist(tournament, "infrared", "Src")
    library_row = ChecklistTemplate.objects.get(tournament=None, name="Soccer Vision")
    url = u("inspection_checklists", tournament)
    if kind == "blank":
        r = host_client.post(url, {"name": "New one", "league_type": "rescue"})
        assert ChecklistTemplate.objects.get(name="New one").items.exists() is False
    elif kind == "copy":
        r = host_client.post(url, {"action": "copy_checklist", "checklist": src.pk})
        assert ChecklistTemplate.objects.get(name="Src (copy)").items.exists()
    else:
        r = host_client.post(url, {"action": "copy", "checklist": library_row.pk})
        assert ChecklistTemplate.objects.get(
            tournament=tournament, source=library_row
        ).items.exists()
    assert r.status_code == 302


def test_duplicate_name_refused(host_client, tournament):
    seed_checklist(tournament, "infrared", "Dup")
    r = host_client.post(
        u("inspection_checklists", tournament),
        {"name": "dup", "league_type": "soccer"},
        follow=True,
    )
    assert "already has a checklist" in r.content.decode()
    assert ChecklistTemplate.objects.filter(name__iexact="dup").count() == 1


def test_unused_checklist_is_deleted_from_the_list_and_a_used_one_is_not(
    host_client, tournament, league
):
    unused = seed_checklist(tournament, "vision", "Unused")
    used = seed_checklist(tournament, "infrared", "Used")
    InspectionPointFactory(league=league, checklist=used)
    url = u("inspection_checklists", tournament)
    page = host_client.get(url).content.decode()
    assert "Switch leagues and delete" in page
    host_client.post(url, {"action": "delete", "checklist": used.pk})
    host_client.post(url, {"action": "delete", "checklist": unused.pk})
    used.refresh_from_db()
    unused.refresh_from_db()
    assert unused.archived and not used.archived


def test_copy_and_edit_items(host_client, tournament):
    c = seed_checklist(tournament, "infrared", "SIR checklist")
    host_client.post(
        u("inspection_checklists", tournament), {"action": "copy_checklist", "checklist": c.pk}
    )
    copy = ChecklistTemplate.objects.get(name="SIR (copy)")
    assert copy.items.count() == c.items.count()
    url = u("inspection_checklist_edit", tournament, pk=copy.pk)
    host_client.post(url, editor_data(copy, add=[{"label": "Tape on", "kind": "bool"}]))
    assert copy.items.filter(label="Tape on").exists()
    item = copy.items.get(label="Tape on")
    host_client.post(
        url, editor_data(copy, edits={item.key: {"label": "Tape off", "active": False}})
    )
    item.refresh_from_db()
    assert item.label == "Tape off" and item.active is False
    keys = list(copy.items.values_list("key", flat=True))
    keys[-1], keys[-2] = keys[-2], keys[-1]
    host_client.post(url, editor_data(copy, order=keys))
    assert list(copy.items.values_list("key", flat=True)) == keys
    assert c.items.count() + 1 == copy.items.count()


def test_delete_switches_leagues_and_keeps_versions(host_client, tournament, league):
    old = seed_checklist(tournament, "infrared", "Old")
    new = seed_checklist(tournament, "vision", "New")
    point = InspectionPointFactory(league=league, checklist=old)
    r = host_client.post(u("inspection_checklist_delete", tournament, pk=old.pk), {})
    assert r.status_code == 400
    r = host_client.post(
        u("inspection_checklist_delete", tournament, pk=old.pk), {"replacement": new.pk}
    )
    assert r.status_code == 302
    point.refresh_from_db()
    old.refresh_from_db()
    assert point.checklist == new and old.archived


# clause: INS-17.4
# clause: INS-17.5
def test_delete_confirmation_offers_no_inspections_preselected(host_client, tournament, league):
    old = seed_checklist(tournament, "infrared", "Old")
    other = seed_checklist(tournament, "vision", "Other")
    InspectionPointFactory(league=league, checklist=old)
    page = host_client.get(u("inspection_checklist_delete", tournament, pk=old.pk)).content.decode()
    assert '<option value="none" selected>No inspections</option>' in page
    assert page.index("No inspections") < page.index("Other")
    assert (
        f'<option value="{other.pk}">Other</option>' in page
        and "selected" not in page.split("Other</option>")[0].split("No inspections")[1]
    )


# clause: INS-17.4
def test_delete_last_checklist_via_no_inspections_logs_points_and_deletion(
    host_client, tournament, league
):
    LeagueInspectionFactory(league=league)
    only = seed_checklist(tournament, "infrared", "Only")
    point = InspectionPointFactory(league=league, checklist=only)
    point_id = point.pk
    url = u("inspection_checklist_delete", tournament, pk=only.pk)
    assert host_client.post(url, {}).status_code == 400
    assert host_client.post(url, {"replacement": "none"}).status_code == 302
    only.refresh_from_db()
    assert only.archived and not InspectionPoint.objects.filter(pk=point_id).exists()
    assert (
        LogEntry.objects.get_for_model(InspectionPoint)
        .filter(object_pk=str(point_id), action=LogEntry.Action.DELETE)
        .exists()
    )
    assert (
        LogEntry.objects.get_for_model(ChecklistTemplate)
        .filter(object_pk=str(only.pk), changes__has_key="archived")
        .exists()
    )


# clause: INS-17.4
def test_delete_with_no_inspections_keeps_recorded_inspections(host_client, tournament, league):
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    c = plain_checklist(tournament, "infrared", "Recorded")
    point = InspectionPointFactory(league=league, checklist=c)
    host_client.post(robot_url(TeamFactory(league=league)), FULL_PASS)
    record = Inspection.objects.get()
    version = record.checklist_version
    url = u("inspection_checklist_delete", tournament, pk=c.pk)
    assert host_client.post(url, {"replacement": "none"}).status_code == 302
    point.refresh_from_db()
    record.refresh_from_db()
    assert point.active is False and record.checklist_version == version
    assert (
        LogEntry.objects.get_for_model(InspectionPoint)
        .filter(object_pk=str(point.pk), changes__has_key="active")
        .exists()
    )


# clause: INS-17.4
def test_delete_can_still_choose_another_checklist_and_logs_it(host_client, tournament, league):
    old = seed_checklist(tournament, "infrared", "Old2")
    new = seed_checklist(tournament, "vision", "New2")
    point = InspectionPointFactory(league=league, checklist=old)
    url = u("inspection_checklist_delete", tournament, pk=old.pk)
    assert host_client.post(url, {"replacement": new.pk}).status_code == 302
    point.refresh_from_db()
    assert point.checklist == new and point.active
    assert (
        LogEntry.objects.get_for_model(InspectionPoint)
        .filter(object_pk=str(point.pk), changes__has_key="checklist")
        .exists()
    )


# clause: INS-17.4
def test_delete_without_permission_is_refused_even_for_no_inspections(
    scorer_client, tournament, league
):
    old = seed_checklist(tournament, "infrared", "Guarded")
    point = InspectionPointFactory(league=league, checklist=old)
    url = u("inspection_checklist_delete", tournament, pk=old.pk)
    assert scorer_client.post(url, {"replacement": "none"}).status_code in (403, 404)
    old.refresh_from_db()
    assert not old.archived and InspectionPoint.objects.filter(pk=point.pk).exists()


def test_assign_popover_existing_new_and_red_box(host_client, tournament, league):
    LeagueInspectionFactory(league=league, mode=None)
    a = seed_checklist(tournament, "infrared", "A")
    b = seed_checklist(tournament, "vision", "B")
    point = InspectionPointFactory(league=league, checklist=a)
    page = host_client.get(
        reverse("inspection:setup", kwargs={"slug": tournament.slug}), {"assign": b.pk}
    ).content.decode()
    assert "Use <em>B</em> for:" in page and "data-assign" in page
    url = reverse("inspection:setup", kwargs={"slug": tournament.slug})
    host_client.post(
        url,
        {"action": "assign", "assign_checklist": b.pk, "target": "existing", "existing": point.pk},
    )
    point.refresh_from_db()
    assert point.checklist == b
    host_client.post(
        url,
        {
            "action": "assign",
            "assign_checklist": a.pk,
            "target": "new",
            "new_league": league.abbrev,
            "new_name": "After repairs",
            "new_moment": "once",
        },
    )
    assert InspectionPoint.objects.filter(name="After repairs", checklist=a).exists()


def test_versions_follow_edits_and_old_records_keep_theirs(host_client, tournament, league):
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    c = plain_checklist(tournament, "infrared", "SIR checklist")
    InspectionPointFactory(league=league, checklist=c)
    team = TeamFactory(league=league)
    host_client.post(robot_url(team), FULL_PASS)
    first = Inspection.objects.get(robot__team=team)
    assert first.checklist_version.number == 1
    host_client.post(
        u("inspection_checklist_edit", tournament, pk=c.pk),
        editor_data(c, add=[{"label": "Extra", "kind": "bool"}]),
    )
    team2 = TeamFactory(league=league)
    host_client.post(robot_url(team2), FULL_PASS)
    assert Inspection.objects.get(robot__team=team2).checklist_version.number == 2
    first.refresh_from_db()
    assert first.checklist_version.number == 1
    page = host_client.get(robot_url(team) + "?date=2000-01-01").content.decode()
    assert page


def _messages(response):
    return [str(m) for m in response.wsgi_request._messages]


@pytest.mark.parametrize("count,expected", [(1, "1 league now has"), (2, "2 leagues now have")])
def test_delete_message_no_inspections_agrees_with_count(host_client, tournament, count, expected):
    c = seed_checklist(tournament, "infrared", "Agree1")
    for _ in range(count):
        InspectionPointFactory(league=LeagueFactory(tournament=tournament), checklist=c)
    url = u("inspection_checklist_delete", tournament, pk=c.pk)
    r = host_client.post(url, {"replacement": "none"})
    assert r.status_code == 302
    assert f"{expected} No inspections." in _messages(r)[0]


def test_delete_message_no_inspections_counts_a_league_with_recorded_inspections(
    host_client, tournament, league
):
    # Its point is switched off, not deleted, and the league still switches.
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    c = plain_checklist(tournament, "infrared", "Recorded2")
    InspectionPointFactory(league=league, checklist=c)
    InspectionPointFactory(league=LeagueFactory(tournament=tournament), checklist=c)
    host_client.post(robot_url(TeamFactory(league=league)), FULL_PASS)
    assert Inspection.objects.count() == 1
    r = host_client.post(
        u("inspection_checklist_delete", tournament, pk=c.pk), {"replacement": "none"}
    )
    assert r.status_code == 302
    assert "2 leagues now have No inspections." in _messages(r)[-1]


@pytest.mark.parametrize("count,expected", [(1, "1 league now uses"), (2, "2 leagues now use")])
def test_delete_message_replacement_agrees_with_count(host_client, tournament, count, expected):
    old = seed_checklist(tournament, "infrared", "Agree2")
    new = seed_checklist(tournament, "vision", "Agree2New")
    for _ in range(count):
        InspectionPointFactory(league=LeagueFactory(tournament=tournament), checklist=old)
    url = u("inspection_checklist_delete", tournament, pk=old.pk)
    r = host_client.post(url, {"replacement": new.pk})
    assert r.status_code == 302
    assert f"{expected} {new.name}." in _messages(r)[0]


@pytest.mark.parametrize(
    "count,expected",
    [(1, "1 recorded inspection that stays as"), (2, "2 recorded inspections that stay as")],
)
def test_delete_page_records_sentence_agrees_with_count(
    host_client, tournament, league, count, expected
):
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    c = plain_checklist(tournament, "infrared", "Agree3")
    InspectionPointFactory(league=league, checklist=c)
    for _ in range(count):
        host_client.post(robot_url(TeamFactory(league=league)), FULL_PASS)
    assert Inspection.objects.count() == count
    page = host_client.get(u("inspection_checklist_delete", tournament, pk=c.pk)).content.decode()
    assert expected in page


# clause: INS-17.confirm
def test_delete_page_says_what_will_be_disabled_when_no_inspections_is_chosen(
    host_client, tournament, league
):
    other_league = LeagueFactory(tournament=tournament)
    old = seed_checklist(tournament, "infrared", "Old")
    InspectionPointFactory(league=league, checklist=old, name="Daily inspection")
    InspectionPointFactory(league=other_league, checklist=old, name="Morning check")
    page = host_client.get(u("inspection_checklist_delete", tournament, pk=old.pk)).content.decode()
    assert f"This will disable Daily inspection ({league.abbrev}). Are you sure?" in page
    assert f"This will disable Morning check ({other_league.abbrev}). Are you sure?" in page
    assert page.count("data-disable-line>") == 2
    assert "inspection point" not in page.lower()


# clause: INS-17.confirm
def test_delete_page_names_a_single_affected_inspection_without_a_league(
    host_client, tournament, league
):
    old = seed_checklist(tournament, "infrared", "Old")
    InspectionPointFactory(league=league, checklist=old, name="Daily inspection")
    page = host_client.get(u("inspection_checklist_delete", tournament, pk=old.pk)).content.decode()
    assert "This will disable Daily inspection. Are you sure?" in page


# clause: INS-17.singular
def test_delete_page_reads_this_league_when_exactly_one_league_is_affected(
    host_client, tournament, league
):
    old = seed_checklist(tournament, "infrared", "Old")
    InspectionPointFactory(league=league, checklist=old)
    page = host_client.get(u("inspection_checklist_delete", tournament, pk=old.pk)).content.decode()
    assert "This league will switch to:" in page and "These leagues will switch to:" not in page
    InspectionPointFactory(league=LeagueFactory(tournament=tournament), checklist=old)
    page = host_client.get(u("inspection_checklist_delete", tournament, pk=old.pk)).content.decode()
    assert "These leagues will switch to:" in page and "This league will switch to:" not in page
