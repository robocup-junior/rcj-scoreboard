"""The Fields & rooms page (#553): a column header opens the location's edit card below the grid,
and a rename saved there shows in the header."""

from playwright.sync_api import expect

from core.tests.factories import FieldFactory


def test_renaming_a_field_from_its_column_header(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    field = FieldFactory(tournament=smoke.tournament, name="Field 7", short_name="F7")
    field.leagues.set([smoke.league])
    page.goto(f"/t/{smoke.tournament.slug}/fields/?day={smoke.tournament.start_date.isoformat()}")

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


def test_leaving_an_edited_card_asks_before_the_changes_are_dropped(host_page, smoke):
    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    for n in (7, 8):
        FieldFactory(tournament=smoke.tournament, name=f"Field {n}", short_name=f"F{n}")
    page.goto(f"/t/{smoke.tournament.slug}/fields/?day={smoke.tournament.start_date.isoformat()}")
    title, name = page.locator("[data-loc-title]"), page.locator("[data-loc-name]")
    question = page.locator(".rcj-dialog", has_text="Discard the changes to Field 7?")

    page.locator(".cal2-lhbtn", has_text="Field 7").first.click()
    name.fill("Pitch 7")
    page.locator(".cal2-lhbtn", has_text="Field 7").first.click()  # its own header: kept
    expect(question).to_have_count(0)
    expect(name).to_have_value("Pitch 7")

    page.locator(".cal2-lhbtn", has_text="Field 8").first.click()
    question.get_by_role("button", name="Keep editing").click()
    expect(title).to_have_text("Field 7")
    expect(name).to_have_value("Pitch 7")

    name.press("Escape")
    question.get_by_role("button", name="Keep editing").click()
    expect(page.locator("[data-loc-panel]")).to_be_visible()
    expect(name).to_have_value("Pitch 7")

    page.locator(".cal2-lhbtn", has_text="Field 8").first.click()
    question.get_by_role("button", name="Discard changes").click()
    expect(title).to_have_text("Field 8")
    expect(name).to_have_value("Field 8")

    page.locator(".cal2-lhbtn", has_text="Field 7").first.click()  # nothing changed: no question
    expect(title).to_have_text("Field 7")
    expect(page.locator(".rcj-dialog")).to_have_count(0)


def test_a_sports_entry_hides_the_other_sports_fields_and_keeps_the_rooms(host_page, smoke):
    from core.models import Field, League
    from core.tests.factories import LeagueFactory

    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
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
    # Row 2: Field types, then + Add fields to its right.
    types = page.get_by_role("link", name="Field types").bounding_box()
    add = page.get_by_role("link", name="+ Add fields").bounding_box()
    assert types["x"] < add["x"]


def test_the_add_page_previews_the_new_columns_then_saves_them(host_page, smoke):
    from core.models import Field

    page = host_page
    page.set_viewport_size({"width": 1600, "height": 1000})
    tournament = smoke.tournament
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

    page.locator("[data-loc-save]").click()
    page.wait_for_url("**/fields/?**")
    assert "sport=soccer" in page.url
    names = set(Field.objects.filter(tournament=tournament).values_list("name", flat=True))
    assert {"Arena 2", "Arena 3", "Arena 4"} <= names
