"""The checklist menu of a league's inspection points on the Setup tab: every checklist of every
sport, grouped by sport. The league's own sport first, with the league's own kind on top, then the
rest of its sport; then the other sports by name. It is the standard pick list, choose one."""

import re

import pytest
from django.urls import reverse

from core.tests.factories import LeagueFactory
from inspection.checklists import seed_checklist
from inspection.tests.factories import (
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
