"""The checklist menu of a league's inspection points on the Setup tab: every checklist of every
sport, grouped by sport. The league's own sport first, with the league's own kind on top, then the
rest of its sport; then the other sports by name. It is the standard pick list, choose one."""

import re

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory
from inspection.checklists import create_checklist, seed_checklist
from inspection.models import ChecklistTemplate
from inspection.tests.factories import (
    ChecklistTemplateFactory,
    InspectionPointFactory,
    LeagueInspectionFactory,
)

pytestmark = pytest.mark.django_db


def _setup_page(client, tournament) -> str:
    return client.get(
        reverse("inspection:setup", kwargs={"slug": tournament.slug})
    ).content.decode()


def _list(page: str, list_id: str) -> str:
    """The markup of the pick list ``list_id``, up to the end of its form."""
    start = page.index(f'id="{list_id}"')
    return page[start : page.index("</form>", start)]


def _menu(page: str, list_id: str) -> list[tuple[str, list[str]]]:
    """``[(sport, [checklist, ...]), ...]`` as the pick list ``list_id`` shows them."""
    menu: list[tuple[str, list[str]]] = []
    for sport, label in re.findall(
        r'<span class="pl-title">([^<]+)</span>|<label class="form-check-label"[^>]*>([^<]+)</label>',
        _list(page, list_id),
    ):
        if sport:
            menu.append((sport, []))
        else:
            menu[-1][1].append(label)
    return menu


# clause: INS-13.2
# clause: IN-02.2
# clause: INS-2.3
@pytest.mark.sweep
def test_the_leagues_own_kind_comes_first_then_its_sport_then_the_other_sports(
    host_client, tournament
):
    sir = LeagueFactory(
        tournament=tournament, abbrev="SIR", name="Soccer Infrared", league_type="soccer"
    )
    infrared = seed_checklist(tournament, "infrared", "Soccer Infrared checklist")
    seed_checklist(tournament, "vision", "Soccer Vision checklist")
    seed_checklist(tournament, "entry_ir", "Soccer Entry Infrared checklist")
    create_checklist(tournament, name="Alpha", sport="soccer")  # made blank: no kind
    seed_checklist(tournament, "rescue_line", "Line rules")
    seed_checklist(tournament, "rescue_maze", "Maze rules")
    # A copy made in the tournament keeps the kind of the checklist it was copied from. Its name
    # sorts first under both SQLite and Postgres collations (no punctuation tie-break).
    copy = create_checklist(
        tournament, name="Copy of Soccer Infrared", sport="soccer", copy_of=infrared
    )
    assert infrared.source is not None and copy.source is None
    assert copy.template_key == infrared.template_key == "infrared"
    LeagueInspectionFactory(league=sir, mode=None)
    point = InspectionPointFactory(league=sir, checklist=infrared, name="Check-in")

    page = _setup_page(host_client, tournament)

    expected = [
        (
            "Soccer",
            [
                "Copy of Soccer Infrared",
                "Soccer Infrared checklist",
                "Alpha",
                "Soccer Entry Infrared checklist",
                "Soccer Vision checklist",
            ],
        ),
        ("Rescue", ["Line rules", "Maze rules"]),
    ]
    assert _menu(page, "add-checklist-SIR") == expected
    # The menu of an existing point is the same menu.
    assert _menu(page, f"point-checklist-{point.pk}") == expected
    assert ChecklistTemplate.objects.filter(tournament=tournament, archived=False).count() == 7


# clause: IN-02.2
def test_a_league_of_another_kind_gets_its_own_first(host_client, tournament):
    sv = LeagueFactory(tournament=tournament, abbrev="SV", name="Soccer Vision")
    seed_checklist(tournament, "infrared", "Soccer Infrared checklist")
    seed_checklist(tournament, "vision", "Soccer Vision checklist")
    page = _setup_page(host_client, tournament)
    assert sv.league_type == "soccer"
    assert _menu(page, "add-checklist-SV") == [
        ("Soccer", ["Soccer Vision checklist", "Soccer Infrared checklist"]),
    ]


@pytest.mark.sweep
def test_the_other_sports_follow_by_name(host_client, tournament):
    LeagueFactory(tournament=tournament, abbrev="RL", name="Rescue Line", league_type="rescue")
    ChecklistTemplateFactory(tournament=tournament, name="Soccer rules", sport="soccer")
    ChecklistTemplateFactory(tournament=tournament, name="Stage rules", sport="onstage")
    ChecklistTemplateFactory(tournament=tournament, name="Line rules", sport="rescue")
    page = _setup_page(host_client, tournament)
    assert [sport for sport, _ in _menu(page, "add-checklist-RL")] == [
        "Rescue",
        "OnStage",
        "Soccer",
    ]


@pytest.mark.sweep
def test_the_menu_is_the_standard_pick_list_choosing_one(host_client, tournament):
    sir = LeagueFactory(
        tournament=tournament, abbrev="SIR", name="Soccer Infrared", league_type="soccer"
    )
    infrared = seed_checklist(tournament, "infrared", "Soccer Infrared checklist")
    line = seed_checklist(tournament, "rescue_line", "Line rules")
    LeagueInspectionFactory(league=sir, mode=None)
    point = InspectionPointFactory(league=sir, checklist=infrared, name="Check-in")
    page = _setup_page(host_client, tournament)
    list_id = f"point-checklist-{point.pk}"
    menu = _list(page, list_id)
    # A pick list (the script adds its search box) of radio rows: one choice.
    assert 'class="picklist" data-picklist' in menu and 'role="radiogroup"' in menu
    assert 'type="checkbox"' not in menu  # no tick on the sport headings
    radios = re.findall(r'<input type="radio" name="checklist" value="([^"]*)"([^>]*)>', menu)
    assert [value for value, _ in radios] == [str(infrared.pk), str(line.pk)]
    assert [value for value, attrs in radios if " checked" in attrs] == [str(infrared.pk)]
    # No "none" row, so the script adds no "0 selected / Clear"; picking submits: no Apply.
    assert 'value=""' not in menu and "Apply" not in menu
    field = page[page.rindex("data-pl-popover", 0, page.index(f'id="{list_id}"')) :]
    assert "data-pl-no-submit" not in field[: field.index(">")]


def test_another_sports_checklist_is_saved_only_after_the_host_confirms(host_client, tournament):
    """IN-046: the menu offers every sport's checklists; picking another sport's asks first, for
    an existing point and for a new one. Slow on purpose: one league serves the four flows."""
    sir = LeagueFactory(
        tournament=tournament, abbrev="SIR", name="Soccer Infrared", league_type="soccer"
    )
    infrared = seed_checklist(tournament, "infrared", "Soccer Infrared checklist")
    line = seed_checklist(tournament, "rescue_line", "Line rules")
    maze = seed_checklist(tournament, "rescue_maze", "Maze rules")
    LeagueInspectionFactory(league=sir, mode=None)
    point = InspectionPointFactory(league=sir, checklist=infrared, name="Check-in")
    url = reverse("inspection:setup", kwargs={"slug": tournament.slug})
    warning = "Line rules is a Rescue checklist. SIR is a Soccer league."

    # An existing point: the red box asks, with the warning and a Change checklist button that
    # posts the pick; confirming changes it.
    data = {"action": "set_checklist", "league": "SIR", "checklist": str(line.pk)}
    asked = host_client.post(url, {**data, "point": str(point.pk)})
    assert asked.status_code == 200
    page = asked.content.decode()
    start = '<div class="alert alert-danger" role="alert" data-confirm="change">'
    assert start in page
    box = page[page.index(start) :]
    box = box[: box.index("</div>")]
    assert f'<p class="mb-1" data-sport-warning>{warning}</p>' in box
    assert f'name="checklist" value="{line.pk}"' in box
    assert "data-confirm-ok>Change checklist</button>" in box
    point.refresh_from_db()
    assert point.checklist == infrared
    confirmed = host_client.post(url, {**data, "point": str(point.pk), "confirm": "1"})
    assert confirmed.status_code == 302
    point.refresh_from_db()
    assert point.checklist == line

    # A new point: the add row warns and nothing is added until the host confirms, naming the
    # checklist; a checklist picked after the warning asks again.
    add = {
        "action": "add_point",
        "league": "SIR",
        "checklist": str(line.pk),
        "name": "After repairs",
        "moment": "once",
    }
    warned = host_client.post(url, add)
    assert warned.status_code == 200 and warning in warned.content.decode()
    assert f'name="confirm" value="{line.pk}"' in warned.content.decode()
    assert not sir.inspection_points.filter(name="After repairs").exists()
    again = host_client.post(url, {**add, "checklist": str(maze.pk), "confirm": str(line.pk)})
    assert again.status_code == 200
    assert "Maze rules is a Rescue checklist." in again.content.decode()
    assert not sir.inspection_points.filter(name="After repairs").exists()

    # A name error after the host's yes keeps the yes: it does not ask again.
    error = host_client.post(url, {**add, "name": "", "confirm": str(line.pk)}).content.decode()
    assert "Give the point a name." in error and "Add it anyway?" not in error
    assert f'name="confirm" value="{line.pk}"' in error
    assert host_client.post(url, {**add, "confirm": str(line.pk)}).status_code == 302
    assert sir.inspection_points.get(name="After repairs").checklist == line
