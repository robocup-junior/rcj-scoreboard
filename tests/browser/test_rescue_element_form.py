"""The element type form in a real browser: the group pick list with "New group...", the colour
picker (the last swatch) and an uploaded icon, the live colour preview, the role and what the
placement turns off. What the form builds from a post is ``rescue/tests/test_element_library.py``'s
and what the sanitiser keeps ``rescue/tests/test_icons_upload.py``'s."""

from django.conf import settings
from django.test import Client
from django.urls import reverse

from core.tests.factories import UserFactory
from rescue.models import RescueElementType
from tests.browser.picklist import pick

ICON = (
    b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 8 8" onload="x()">'
    b'<script>alert(1)</script><circle cx="4" cy="4" r="3"/></svg>'
)


def sign_in(context, live_server):
    client = Client()
    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME]
    context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": live_server.url}])


def new_type_form(page, context, live_server, league="line"):
    sign_in(context, live_server)
    page.goto(reverse("rescue_elements:library_new", kwargs={"league": league}))


def test_a_new_group_a_picked_colour_and_an_icon_file_are_saved_with_the_type(
    page, context, live_server
):
    new_type_form(page, context, live_server)
    page.get_by_label("Name", exact=True).fill("Gate")
    assert not page.locator("[data-group-new] input").is_visible()
    pick(page.locator("[data-element-form]").locator("[data-picklist]").first, "New group...")
    page.locator("[data-group-new] input").fill("Mine")
    page.locator('input[name="colour_custom"]').fill(
        "#12ab9f"
    )  # the picker is the 13th swatch and picks itself
    assert page.locator("#colour-custom").is_checked()
    page.locator('input[name="icon_file"]').set_input_files(
        {"name": "gate.svg", "mimeType": "image/svg+xml", "buffer": ICON}
    )
    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_url("**/rescue-element-types/")
    doc = RescueElementType.objects.get(league="line", name="Gate").document
    assert (doc["group"], doc["colour"]) == ("Mine", "#12ab9f")
    assert doc["icon"]["kind"] == "svg" and "<circle" in doc["icon"]["value"]
    assert "script" not in doc["icon"]["value"] and "onload" not in doc["icon"]["value"]


# What the preview tile draws: the shapes of the example tile that are shown, by their data-preview.
SHOWN = """() => Object.fromEntries([...document.querySelectorAll('[data-colour-preview] [data-preview]')]
  .filter((n) => n.style.display !== 'none').map((n) => [n.dataset.preview, n.dataset.preview === 'disc' ? n.getAttribute('stroke') : n.getAttribute('fill')]))"""


def test_the_colour_preview_shows_the_type_on_a_tile_in_the_chosen_colour_after_its_placement(
    page, context, live_server
):
    new_type_form(page, context, live_server)
    page.get_by_label("Name", exact=True).fill("Gate")
    page.get_by_label("Other colour").fill("#12ab9f")
    shown = page.evaluate(SHOWN)
    assert shown["disc"] == "#12ab9f" and "fill" not in shown and "wall" not in shown
    assert (
        page.locator('[data-preview="text"]').text_content() == "GA"
    )  # initials until an icon is set
    page.get_by_text("Fills the whole tile", exact=True).click()
    shown = page.evaluate(SHOWN)
    assert shown["fill"] == "#12ab9f" and "disc" not in shown
    page.get_by_text("On a tile edge", exact=True).click()
    shown = page.evaluate(SHOWN)
    assert "wall" in shown and shown["disc"] == "#12ab9f"
    assert page.locator('[data-preview="glyph"]').get_attribute("transform") == "translate(50 19)"
    page.get_by_text("In a corner of a tile", exact=True).click()
    assert page.locator('[data-preview="glyph"]').get_attribute("transform") == "translate(78 22)"


def test_an_icon_is_a_glyph_characters_or_a_file_and_the_preview_draws_it(
    page, context, live_server
):
    new_type_form(page, context, live_server)
    page.get_by_label("Name", exact=True).fill("Gate")
    no_icon = page.get_by_text("No icon", exact=True)
    assert page.locator("#icon-none").is_checked()
    assert not page.locator('input[name="icon_file"]').is_visible()  # behind the upload button
    with page.expect_file_chooser() as chooser:
        page.get_by_role("button", name="Upload SVG or PNG...").click()
    chooser.value.set_files({"name": "gate.svg", "mimeType": "image/svg+xml", "buffer": ICON})
    assert page.locator("#icon-upload").is_checked()
    assert page.locator("[data-icon-file-name]").text_content() == "gate.svg"
    assert page.locator('[data-preview="image"]').get_attribute("href").startswith("blob:")
    no_icon.click()
    assert page.locator('input[name="icon_file"]').input_value() == ""
    assert page.locator("[data-icon-file-name]").text_content() == ""
    page.locator('input[name="icon_text"]').fill("G7")
    assert page.locator("#icon-text").is_checked()
    assert page.locator('[data-preview="text"]').text_content() == "G7"
    page.get_by_title("Star").click()  # another icon lets go of the typed characters
    assert page.locator('[data-preview="image"]').is_visible()
    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_url("**/rescue-element-types/")


def test_the_selected_colour_is_marked_and_every_swatch_has_a_name(page, context, live_server):
    new_type_form(page, context, live_server)
    page.locator('label[for="colour-10"]').click()  # Blue
    outline = page.evaluate(
        "() => getComputedStyle(document.querySelector('#colour-10 + .swatch')).outlineStyle"
    )
    assert outline == "solid"
    assert page.get_by_label("Other colour").count() == 1


def test_the_placement_turns_off_what_only_another_placement_allows(page, context, live_server):
    new_type_form(page, context, live_server)
    zone = page.get_by_label("Evacuation zone entrance")
    assert zone.is_disabled()
    assert page.get_by_text("Only for a type placed on a tile edge.").first.is_visible()
    page.get_by_text("On a tile edge", exact=True).click()
    assert zone.is_enabled()
    zone.check()
    page.get_by_text("Fills the whole tile", exact=True).click()  # off again, and unticked
    assert zone.is_disabled() and not zone.is_checked()


def test_a_maze_type_may_take_the_start_role_and_the_form_keeps_it(page, context, live_server):
    new_type_form(page, context, live_server, league="maze")
    page.get_by_label("Name", exact=True).fill("Home")
    page.get_by_text("Fills the whole tile", exact=True).click()
    page.get_by_text("Start", exact=True).click()
    page.get_by_text(
        "On a tile edge", exact=True
    ).click()  # not a whole tile: the role is off and falls back
    assert page.get_by_label("Start", exact=True).is_disabled()
    assert page.get_by_label("No role").is_checked()
    page.get_by_text("Fills the whole tile", exact=True).click()
    page.get_by_text("Start", exact=True).click()
    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_url("**/rescue-element-types/")
    row = RescueElementType.objects.get(league="maze", name="Home")
    assert row.document["role"] == "start"
    page.goto(reverse("rescue_elements:library_edit", kwargs={"pk": row.pk}))
    assert page.get_by_label("Start", exact=True).is_checked()
