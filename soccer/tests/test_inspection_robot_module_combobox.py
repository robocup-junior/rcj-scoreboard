"""The robot inspection page enhances its "attach existing module" picker
into a searchable combobox. The filtering runs in the browser
(static/js/module_combobox.js); here we assert the server renders the hooks
it needs: the marked form, the script, and per-option [data-search] data
that includes the module type (which the visible option label omits)."""

import pytest

from core.tests.factories import make_editor
from soccer.models import Module
from soccer.tests.factories import make_robot_setup, robot_inspection_url

pytestmark = pytest.mark.django_db


def test_attach_picker_is_a_searchable_combobox(client):
    league, robot = make_robot_setup()
    # An unassigned module in this tournament: it feeds the attach picker.
    Module.objects.create(
        tournament=league.tournament,
        mac_address="AA:BB:CC:DD:EE:01",
        label="spare-comm",
        module_type="sensor",
    )
    client.force_login(make_editor(league.tournament))
    html = client.get(robot_inspection_url(league, robot.team, robot.number)).content.decode()

    assert "js/module_combobox.js" in html
    assert "data-module-combobox" in html
    # The option's search blob carries MAC + label + type, so a search for a
    # module type matches even though the visible label is only "MAC · label".
    assert "data-search=" in html
    assert "AA:BB:CC:DD:EE:01" in html
    assert "sensor" in html


def test_no_attach_picker_when_no_unassigned_modules(client):
    # Scope guard: with nothing to attach, the picker (and its combobox hook)
    # is not rendered at all.
    league, robot = make_robot_setup()
    client.force_login(make_editor(league.tournament))
    html = client.get(robot_inspection_url(league, robot.team, robot.number)).content.decode()
    assert "data-module-combobox" not in html
