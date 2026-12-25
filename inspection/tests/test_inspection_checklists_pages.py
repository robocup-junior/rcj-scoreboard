"""Checklist management (W3-C2): list, create, copy, edit items, assign, delete, versions."""

import pytest
from auditlog.models import LogEntry

from core.tests.factories import TeamFactory, TournamentFactory
from inspection.checklists import seed_checklist
from inspection.library import import_bundled
from inspection.models import ChecklistTemplate, Inspection, InspectionPoint
from inspection.tests.editor import editor_data
from inspection.tests.factories import (
    FULL_PASS,
    InspectionPointFactory,
    LeagueInspectionFactory,
    plain_checklist,
    robot_url,
)
from tests.helpers import url

pytestmark = pytest.mark.django_db


def u(name, tournament, **kw):
    return url(f"inspection:{name.removeprefix('inspection_')}", tournament, **kw)


def test_the_checklist_list_creates_copies_edits_assigns_and_deletes(
    host_client, client_for, tournament, league
):
    """Slow on purpose: one tournament and login serve the list, the editor flow and the assign
    popover, so each step builds on the checklists of the one before."""
    page_url = u("inspection_checklists", tournament)
    before = ChecklistTemplate.objects.count()
    response = host_client.post(page_url, {})
    assert response.status_code == 302
    assert ChecklistTemplate.objects.count() == before, "a post without a name writes nothing"

    # Create three ways: blank, copy of a tournament checklist, copy of a library row.
    import_bundled()
    src = seed_checklist(tournament, "infrared", "Src")
    library_row = ChecklistTemplate.objects.get(tournament=None, name="Soccer Vision")
    assert (
        host_client.post(page_url, {"name": "New one", "league_type": "rescue"}).status_code == 302
    )
    assert ChecklistTemplate.objects.get(name="New one").items.exists() is False
    response = host_client.post(page_url, {"action": "copy_checklist", "checklist": src.pk})
    assert response.status_code == 302
    assert ChecklistTemplate.objects.get(name="Src (copy)").items.exists()
    response = host_client.post(page_url, {"action": "copy", "checklist": library_row.pk})
    assert response.status_code == 302
    assert ChecklistTemplate.objects.get(tournament=tournament, source=library_row).items.exists()

    # A duplicate name is refused.
    r = host_client.post(page_url, {"name": "src", "league_type": "soccer"}, follow=True)
    assert "already has a checklist" in r.content.decode()
    assert ChecklistTemplate.objects.filter(name__iexact="src").count() == 1
    with pytest.raises(ValueError, match="already has a checklist"):
        seed_checklist(tournament, "infrared", "Src")
    assert seed_checklist(TournamentFactory(), "infrared", "Src").name == "Src"

    # An unused checklist is deleted from the list; one in use waits (the red box has its own
    # test in test_checklist_delete_in_use).
    unused = seed_checklist(tournament, "vision", "Unused")
    used = seed_checklist(tournament, "infrared", "Used")
    InspectionPointFactory(league=league, checklist=used, name="Uses the Used checklist")
    assert 'data-confirm="Delete Unused? ' in host_client.get(page_url).content.decode()
    host_client.post(page_url, {"action": "delete", "checklist": used.pk})
    host_client.post(page_url, {"action": "delete", "checklist": unused.pk})
    used.refresh_from_db()
    unused.refresh_from_db()
    assert unused.archived and not used.archived
    guarded = seed_checklist(tournament, "infrared", "Guarded")
    response = client_for("referee").post(page_url, {"action": "delete", "checklist": guarded.pk})
    guarded.refresh_from_db()
    assert response.status_code in (403, 404) and not guarded.archived

    # Copy and edit items.
    c = seed_checklist(tournament, "infrared", "SIR checklist")
    host_client.post(page_url, {"action": "copy_checklist", "checklist": c.pk})
    copy = ChecklistTemplate.objects.get(name="SIR (copy)")
    assert copy.items.count() == c.items.count()
    edit = u("inspection_checklist_edit", tournament, pk=copy.pk)
    host_client.post(edit, editor_data(copy, add=[{"label": "Tape on", "kind": "bool"}]))
    assert copy.items.filter(label="Tape on").exists()
    item = copy.items.get(label="Tape on")
    host_client.post(
        edit, editor_data(copy, edits={item.key: {"label": "Tape off", "active": False}})
    )
    item.refresh_from_db()
    assert item.label == "Tape off" and item.active is False
    keys = list(copy.items.values_list("key", flat=True))
    keys[-1], keys[-2] = keys[-2], keys[-1]
    host_client.post(edit, editor_data(copy, order=keys))
    assert list(copy.items.values_list("key", flat=True)) == keys
    assert c.items.count() + 1 == copy.items.count()

    # The assign popover: an existing point, then a new one.
    LeagueInspectionFactory(league=league, mode=None)
    a = seed_checklist(tournament, "infrared", "A")
    b = seed_checklist(tournament, "vision", "B")
    point = InspectionPointFactory(league=league, checklist=a)
    setup = url("inspection:setup", tournament)
    response = host_client.get(setup, {"assign": b.pk})
    assert response.context["assign"]["checklist"] == b
    html = response.content.decode()
    assert 'name="new_league"' in html and 'type="radio"' in html
    assert 'for="assign-new-league_0"' in html  # the radios have labels
    assert f'value="{league.abbrev}"' in html
    host_client.post(
        setup,
        {"action": "assign", "assign_checklist": b.pk, "target": "existing", "existing": point.pk},
    )
    point.refresh_from_db()
    assert point.checklist == b
    host_client.post(
        setup,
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


@pytest.mark.sweep
def test_versions_follow_edits_and_old_records_keep_theirs_when_the_checklist_is_deleted(
    host_client, tournament, league
):
    LeagueInspectionFactory(league=league, mode=None, robots_per_team=1)
    c = plain_checklist(tournament, "infrared", "SIR checklist")
    point = InspectionPointFactory(league=league, checklist=c)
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

    # Deleting the checklist is logged and keeps its versions.
    version = first.checklist_version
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
    first.refresh_from_db()
    assert c.archived and first.checklist_version == version
    assert (
        LogEntry.objects.get_for_model(ChecklistTemplate)
        .filter(object_pk=str(c.pk), changes__has_key="archived")
        .exists()
    )
