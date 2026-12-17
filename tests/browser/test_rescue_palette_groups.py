"""The palette's "Element groups" pick list, in a real browser: unticking a group hides its chips, ticking
it brings them back, and the choice is kept for the next visit. Which groups are offered is
``rescue/tests/test_palette_groups.py``'s."""

from playwright.sync_api import expect

from rescue.elements.seeds import seed_types
from rescue.tests.factories import RescueMazeMapFactory
from rescue.tests.maze_map_editor_helpers import _maze_stage, maze_document
from tests.browser.map_builder import open_editor

GROUP = "Maze victims 2026"


def tick(page, group, on):
    """Tick or untick the row of ``group`` in the pick list (opening its field first)."""
    box = page.locator(f'#palette-groups input[value="{group}"]')
    if not box.is_visible():
        page.locator("[data-palette-groups] [data-pl-pop-btn]").click()
    box.set_checked(on)


def test_unticking_a_group_hides_its_chips_and_the_choice_survives_a_reload(host_page, smoke):
    page = host_page
    stage = _maze_stage(smoke.tournament)
    map_ = RescueMazeMapFactory(
        stage=stage,
        definition=maze_document(types=[seed_types("maze")["start"], seed_types("maze")["phi"]]),
    )
    open_editor(page, stage, map_)
    chip = page.locator('.med-palette [data-arm="phi"]')
    expect(chip).to_have_count(1)

    tick(page, GROUP, False)
    expect(chip).to_have_count(0)
    expect(page.locator('.med-palette [data-arm="start"]')).to_have_count(1)

    open_editor(page, stage, map_)
    expect(chip).to_have_count(0)

    tick(page, GROUP, True)
    expect(chip).to_have_count(1)
