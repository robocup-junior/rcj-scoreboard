"""Checklist management (W3-C2): list, create, copy, edit items, assign, delete, versions."""

import pytest
from auditlog.models import LogEntry
from django.urls import reverse

from core.tests.factories import TeamFactory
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
    assert "Switch leagues and delete" not in page
    assert "In use by 1 league (IR) &middot; change it on the" in page
    setup = reverse("inspection:setup", kwargs={"slug": tournament.slug})
    assert f'<a href="{setup}">Setup tab</a>' in page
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


def test_a_checklist_in_use_cannot_be_deleted_and_says_why(host_client, tournament, league):
    used = seed_checklist(tournament, "infrared", "Used2")
    point = InspectionPointFactory(league=league, checklist=used)
    response = host_client.post(
        u("inspection_checklists", tournament), {"action": "delete", "checklist": used.pk}
    )
    used.refresh_from_db()
    point.refresh_from_db()
    assert not used.archived and point.checklist == used and point.active
    assert "cannot be deleted: In use by 1 league (IR)" in _messages(response)[0]


def test_the_sport_stays_in_the_setup_link_of_an_in_use_checklist(host_client, tournament, league):
    used = seed_checklist(tournament, "infrared", "Used3")
    InspectionPointFactory(league=league, checklist=used)
    page = host_client.get(u("inspection_checklists", tournament) + "?sport=soccer")
    setup = reverse("inspection:setup", kwargs={"slug": tournament.slug})
    assert f'<a href="{setup}?sport=soccer">Setup tab</a>' in page.content.decode()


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


def test_deleting_without_permission_is_refused(scorer_client, tournament, league):
    old = seed_checklist(tournament, "infrared", "Guarded")
    response = scorer_client.post(
        u("inspection_checklists", tournament), {"action": "delete", "checklist": old.pk}
    )
    old.refresh_from_db()
    assert response.status_code in (403, 404) and not old.archived
