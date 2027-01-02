"""The Fields & rooms page (#553): a column header opens the location's edit card below the grid,
and a rename saved there shows in the header."""

import pytest
from django.db import transaction
from playwright.sync_api import expect

from core.fields.setup import NamesError, add_fields
from core.models import Field, League
from core.models.field import OTHER_TABLE_TYPE
from core.tests.factories import FieldFactory, LeagueFactory


@pytest.mark.console_errors_ok("the refused save answers 400")
def test_after_a_refused_add_the_line_says_nothing_was_added(host_page, smoke):
    page = host_page
    page.goto(f"/t/{smoke.tournament.slug}/fields/add/?sport=soccer")
    # Added by someone else since the page opened, so the page cannot know the name is taken.
    FieldFactory(tournament=smoke.tournament, name="Arena 1", short_name="A1")
    preview = page.locator("[data-loc-preview]")
    page.locator("[data-loc-names]").fill("Arena 1")
    expect(preview).to_have_text("Creates Arena 1.")
    page.locator("[data-loc-save]").click()
    expect(page.locator("[data-loc-error]")).to_be_visible()
    expect(preview).to_have_text("Nothing was added: see the message above.")
    # Until something is changed.
    page.locator("[data-loc-names]").fill("Annex 4")
    expect(preview).to_have_text("Creates Annex 4.")


def _save_would_say(tournament, names):
    """The line for ``names`` by the server's own check: its refusal, or what it would create."""
    try:
        with transaction.atomic():
            add_fields(tournament, table_type=OTHER_TABLE_TYPE, leagues=[], names=names)
            transaction.set_rollback(True)
    except NamesError as refusal:
        return f"Save would add nothing. {refusal}"
    return f"Creates {', '.join(names)}."


def test_the_line_for_full_names_says_what_save_would_answer(host_page, smoke):
    """#945: the line under the form said "Creates …" for names that Save then refused. The
    page works the refusals out a second time, in the script, so each kind is held against the
    server's answer."""
    page = host_page
    tournament = smoke.tournament
    FieldFactory(tournament=tournament, name="Arena 1", short_name="A1")
    FieldFactory(tournament=tournament, name="Hall 7", short_name="A long way to the ha")
    page.goto(f"/t/{tournament.slug}/fields/add/?sport=soccer")
    preview = page.locator("[data-loc-preview]")
    refused = 0
    for names in (
        ["Friendly Match Arena"],  # no number
        ["Arena \u0661"],  # an Arabic-Indic one: a digit that is not 0 to 9 is a number
        ["Annex 4", "arena 1"],  # in use, but for case
        ["Annex 4", "annex 4"],  # twice in the list
        ["Straße 1", "STRASSE 1"],  # twice, by more than lower case
        ["Arena 2" + "x" * 114],  # too long
        ["A long way to the gate 12345678901"],  # the short name loses the number
        ["A long way to the hall 12345678901"],  # ... and gets a count where it is taken
        ["A long way to the hall 12"],  # ... or keeps a shorter number
        ["Annex 4", "Friendly Arena 2"],
    ):
        line = _save_would_say(tournament, names)
        refused += line.startswith("Save would add nothing.")
        page.locator("[data-loc-names]").fill("\n".join(names))
        expect(preview).to_have_text(line)
        expect(page.locator(".cal2-lhnew")).to_have_count(0 if "nothing" in line else len(names))
    assert refused == 6


def test_the_fields_page_edit_card_the_sports_entry_and_the_add_page(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    field = FieldFactory(tournament=smoke.tournament, name="Field 7", short_name="F7")
    field.leagues.set([smoke.league])
    FieldFactory(tournament=smoke.tournament, name="Field 8", short_name="F8")
    page.goto(f"/t/{smoke.tournament.slug}/fields/?day={smoke.tournament.start_date.isoformat()}")

    # Stage 1, a column header opens the edit card below the grid; a rename shows in the header.
    page.locator(".cal2-lhbtn", has_text="Field 7").first.click()
    panel = page.locator("[data-loc-panel]")
    expect(panel).to_be_visible()
    expect(page.locator("[data-loc-title]")).to_have_text("Field 7")
    # The card sits below the grid, and its leagues are the compact drop-down naming the picks.
    # Both are measured in one go: the page scrolls the card into view right after it opens.
    card_top, grid_bottom = page.evaluate(
        """() => [document.querySelector('[data-loc-panel]').getBoundingClientRect().top,
                  document.querySelector('[data-calendar-host]').getBoundingClientRect().bottom]"""
    )
    assert card_top >= grid_bottom
    drop = panel.locator('[data-loc-leagues="soccer"] summary')
    expect(drop).to_have_text(f"Leagues: {smoke.league.abbrev}")
    drop.click()
    panel.get_by_role("button", name="Clear").click()
    expect(drop).to_have_text("Leagues: every soccer league")
    page.locator("[data-loc-name]").fill("Pitch 7")
    page.locator("[data-loc-save]").click()

    expect(page.locator(".cal2-lhbtn", has_text="Pitch 7").first).to_be_visible()
    expect(page.locator(".cal2-lhbtn", has_text="Field 7")).to_have_count(0)
    field.refresh_from_db()
    assert field.name == "Pitch 7"
    assert not field.leagues.exists()  # none picked: every soccer league plays here

    # Stage 2, leaving an edited card asks before the changes are dropped.
    title, name = page.locator("[data-loc-title]"), page.locator("[data-loc-name]")
    question = page.locator(".rcj-dialog", has_text="Discard the changes to Pitch 7?")
    page.locator(".cal2-lhbtn", has_text="Pitch 7").first.click()
    expect(title).to_have_text("Pitch 7")
    name.fill("Edited 7")
    page.locator(".cal2-lhbtn", has_text="Pitch 7").first.click()  # its own header: kept
    expect(question).to_have_count(0)
    expect(name).to_have_value("Edited 7")

    page.locator(".cal2-lhbtn", has_text="Field 8").first.click()
    question.get_by_role("button", name="Keep editing").click()
    expect(title).to_have_text("Pitch 7")
    expect(name).to_have_value("Edited 7")

    name.press("Escape")
    question.get_by_role("button", name="Keep editing").click()
    expect(page.locator("[data-loc-panel]")).to_be_visible()
    expect(name).to_have_value("Edited 7")

    page.locator(".cal2-lhbtn", has_text="Field 8").first.click()
    question.get_by_role("button", name="Discard changes").click()
    expect(title).to_have_text("Field 8")
    expect(name).to_have_value("Field 8")

    page.locator(".cal2-lhbtn", has_text="Pitch 7").first.click()  # nothing changed: no question
    expect(title).to_have_text("Pitch 7")
    expect(page.locator(".rcj-dialog")).to_have_count(0)

    # Stage 3, a sports entry hides the other sports' fields and keeps the rooms.
    tournament = smoke.tournament
    LeagueFactory(tournament=tournament, abbrev="RL", league_type=League.Type.RESCUE)
    FieldFactory(tournament=tournament, name="Pitch 9", short_name="P9").leagues.set([smoke.league])
    FieldFactory(tournament=tournament, name="Line 9", short_name="L9", group=Field.Group.RESCUE)
    FieldFactory(tournament=tournament, name="Hall 9", short_name="H9", group=Field.Group.ROOM)
    day = tournament.start_date.isoformat()

    page.goto(f"/t/{tournament.slug}/fields/?sport=rescue&day={day}")
    heads = page.locator(".cal2-lhbtn")
    expect(heads.filter(has_text="Line 9")).to_have_count(1)
    expect(heads.filter(has_text="Hall 9")).to_have_count(1)
    expect(heads.filter(has_text="Pitch 9")).to_have_count(0)
    page.locator(".cal2-shows > summary").click()
    expect(page.locator("#cal2-show input[name=show]")).to_have_count(3)  # RL, Rooms, Other

    page.goto(f"/t/{tournament.slug}/fields/?day={day}")
    page.locator(".cal2-shows > summary").click()
    page.locator(f'#cal2-show input[value="soccer:{smoke.league.pk}"]').check()
    expect(heads.filter(has_text="Pitch 9")).to_have_count(1)
    expect(heads.filter(has_text="Hall 9")).to_have_count(0)
    expect(page.locator("[data-show-summary]")).to_have_text(f"Show: {smoke.league.abbrev}")

    # The add page previews the new columns, then saves them.
    FieldFactory(tournament=tournament, name="Arena 1", short_name="A1").leagues.set([smoke.league])
    page.goto(f"/t/{tournament.slug}/fields/?sport=soccer&day={tournament.start_date.isoformat()}")
    page.locator("[data-add-fields]").click()
    page.wait_for_url("**/fields/add/**")

    page.locator("[data-loc-prefix]").fill("Arena")
    page.locator("[data-loc-count]").fill("3")
    new = page.locator(".cal2-lhnew")
    expect(new).to_have_count(3)
    expect(new.first).to_contain_text("Arena 2 (new)")
    expect(page.locator(".cal2-lhbtn", has_text="Arena 1")).to_have_count(1)
    assert not Field.objects.filter(tournament=tournament, name="Arena 2").exists()

    # Full names, one per line, replace the numbered columns until the box is emptied.
    page.locator("[data-loc-names]").fill("Main Hall 3\n\n  Annex   4 ")
    expect(new).to_have_count(2)
    expect(new.last).to_contain_text("Annex 4 (new)")
    expect(page.locator("[data-loc-preview]")).to_have_text("Creates Main Hall 3, Annex 4.")
    page.locator("[data-loc-names]").fill("")
    expect(new).to_have_count(3)

    page.locator("[data-loc-save]").click()
    page.wait_for_url("**/fields/?**")
    assert "sport=soccer" in page.url
    names = set(Field.objects.filter(tournament=tournament).values_list("name", flat=True))
    assert {"Arena 2", "Arena 3", "Arena 4"} <= names
