"""The checklist menu of a league's inspection points on the Setup tab: every checklist of every
sport, grouped by sport. The league's own sport first, with the league's own kind on top, then the
rest of its sport; then the other sports by name. It is the standard pick list, choose one."""

import pytest

from core.tests.factories import LeagueFactory
from inspection.checklists import seed_checklist
from inspection.tests.factories import (
    InspectionPointFactory,
    LeagueInspectionFactory,
)
from tests.helpers import url

pytestmark = pytest.mark.django_db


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
    page_url = url("inspection:setup", tournament)
    warning = "Line rules is a Rescue checklist. SIR is a Soccer league."

    # An existing point: the red box asks, with the warning and a Change checklist button that
    # posts the pick; confirming changes it.
    data = {"action": "set_checklist", "league": "SIR", "checklist": str(line.pk)}
    asked = host_client.post(page_url, {**data, "point": str(point.pk)})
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
    confirmed = host_client.post(page_url, {**data, "point": str(point.pk), "confirm": "1"})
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
    warned = host_client.post(page_url, add)
    assert warned.status_code == 200 and warning in warned.content.decode()
    assert f'name="confirm" value="{line.pk}"' in warned.content.decode()
    assert not sir.inspection_points.filter(name="After repairs").exists()
    again = host_client.post(page_url, {**add, "checklist": str(maze.pk), "confirm": str(line.pk)})
    assert again.status_code == 200
    assert "Maze rules is a Rescue checklist." in again.content.decode()
    assert not sir.inspection_points.filter(name="After repairs").exists()

    # A name error after the host's yes keeps the yes: it does not ask again.
    error = host_client.post(
        page_url, {**add, "name": "", "confirm": str(line.pk)}
    ).content.decode()
    assert "Give the point a name." in error and "Add it anyway?" not in error
    assert f'name="confirm" value="{line.pk}"' in error
    assert host_client.post(page_url, {**add, "confirm": str(line.pk)}).status_code == 302
    assert sir.inspection_points.get(name="After repairs").checklist == line
