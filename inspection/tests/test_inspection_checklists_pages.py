"""Checklist management (W3-C2): list, create, copy, edit items, assign, delete, versions."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.factories import TeamFactory
from inspection.checklists import seed_checklist
from inspection.library import import_bundled
from inspection.models import ChecklistTemplate, Inspection, InspectionPoint, LeagueInspection
from inspection.tests.editor import editor_data
from inspection.tests.factories import (
    FULL_PASS,
    InspectionPointFactory,
    LeagueInspectionFactory,
    league_checklist,
    plain_checklist,
    robot_url,
)

pytestmark = pytest.mark.django_db


def u(name, tournament, **kw):
    return reverse(
        f"inspection:{name.removeprefix('inspection_')}", kwargs={"slug": tournament.slug, **kw}
    )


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


def test_unused_checklist_is_deleted_from_the_list_and_a_used_one_asks_first(
    host_client, tournament, league
):
    unused = seed_checklist(tournament, "vision", "Unused")
    used = seed_checklist(tournament, "infrared", "Used")
    InspectionPointFactory(league=league, checklist=used)
    url = u("inspection_checklists", tournament)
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


def test_assign_popover_existing_new_and_red_box(host_client, tournament, league):
    LeagueInspectionFactory(league=league, mode=None)
    a = seed_checklist(tournament, "infrared", "A")
    b = seed_checklist(tournament, "vision", "B")
    point = InspectionPointFactory(league=league, checklist=a)
    url = reverse("inspection:setup", kwargs={"slug": tournament.slug})
    response = host_client.get(url, {"assign": b.pk})
    assert response.context["assign"]["checklist"] == b
    html = response.content.decode()
    assert 'name="new_league"' in html and 'type="radio"' in html
    assert 'for="assign-new-league_0"' in html  # the radios have labels
    assert f'value="{league.abbrev}"' in html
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
    extra = c.items.get(label="Extra").key
    host_client.post(robot_url(team2), {**FULL_PASS, f"crit_{extra}": "true"})
    assert Inspection.objects.get(robot__team=team2).checklist_version.number == 2
    first.refresh_from_db()
    assert first.checklist_version.number == 1


# IN-034
def test_switching_an_item_off_for_a_league_asks_naming_it_is_logged_and_undone(
    host_client, tournament, league
):
    profile = LeagueInspectionFactory(league=league)
    label = league_checklist(league).items.get(key="handle").label
    url = u("inspection_setup", tournament)
    body = {"action": "switch_off_item", "league": league.abbrev, "item": "handle"}
    asked = host_client.post(url, body)
    profile.refresh_from_db()
    assert profile.switched_off == []
    assert asked.context["blocks"][0]["confirm"]["item"] == label
    assert 'data-confirm="switch_off"' in asked.content.decode()
    host_client.post(url, {**body, "confirm": "1"})
    profile.refresh_from_db()
    assert profile.switched_off == ["handle"]
    assert (
        LogEntry.objects.get_for_model(LeagueInspection)
        .filter(object_pk=str(profile.pk), changes__has_key="switched_off")
        .exists()
    )
    assert 'data-switched-off="handle"' in host_client.get(url).content.decode()
    host_client.post(url, {"action": "switch_on_item", "league": league.abbrev, "item": "handle"})
    profile.refresh_from_db()
    assert profile.switched_off == []


def _messages(response):
    return [str(m) for m in response.wsgi_request._messages]


# clause: INS-17.1
def test_deleting_a_checklist_in_use_asks_first_and_changes_nothing(
    host_client, tournament, league
):
    used = seed_checklist(tournament, "infrared", "Used2")
    point = InspectionPointFactory(league=league, checklist=used)
    response = host_client.post(
        u("inspection_checklists", tournament), {"action": "delete", "checklist": used.pk}
    )
    used.refresh_from_db()
    point.refresh_from_db()
    assert not used.archived and point.checklist == used and point.active
    assert response.status_code == 200 and not _messages(response)
    assert "Used by IR. This league will switch to:" in response.content.decode()


def test_deleting_an_unused_checklist_is_logged_and_keeps_its_versions(
    host_client, tournament, league
):
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    c = plain_checklist(tournament, "infrared", "Recorded")
    point = InspectionPointFactory(league=league, checklist=c)
    host_client.post(robot_url(TeamFactory(league=league)), FULL_PASS)
    record = Inspection.objects.get()
    version = record.checklist_version
    host_client.post(
        u("inspection_setup", tournament),
        {"action": "remove_point", "league": league.abbrev, "point": point.pk, "confirm": "1"},
    )
    point.refresh_from_db()
    assert point.active is False  # records exist: switched off, not deleted
    host_client.post(
        u("inspection_checklists", tournament), {"action": "delete", "checklist": c.pk}
    )
    c.refresh_from_db()
    record.refresh_from_db()
    assert c.archived and record.checklist_version == version
    assert (
        LogEntry.objects.get_for_model(ChecklistTemplate)
        .filter(object_pk=str(c.pk), changes__has_key="archived")
        .exists()
    )


def test_deleting_without_permission_is_refused(client_for, tournament, league):
    old = seed_checklist(tournament, "infrared", "Guarded")
    response = client_for("referee").post(
        u("inspection_checklists", tournament), {"action": "delete", "checklist": old.pk}
    )
    old.refresh_from_db()
    assert response.status_code in (403, 404) and not old.archived
