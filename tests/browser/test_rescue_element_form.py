"""The element type form in a real browser: the group pick list with "New group...", the colour
picker and an uploaded icon. What the form builds from a post is ``rescue/tests/test_element_library.py``'s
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


def test_a_new_group_a_picked_colour_and_an_icon_file_are_saved_with_the_type(
    page, context, live_server
):
    client = Client()
    client.force_login(UserFactory(is_superuser=True, is_staff=True))
    cookie = client.cookies[settings.SESSION_COOKIE_NAME]
    context.add_cookies([{"name": cookie.key, "value": cookie.value, "url": live_server.url}])
    page.goto(reverse("rescue_elements:library_new", kwargs={"league": "line"}))
    page.get_by_label("Name", exact=True).fill("Gate")
    assert not page.locator("[data-group-new] input").is_visible()
    pick(page.locator("[data-element-form]").locator("[data-picklist]").first, "New group...")
    page.locator("[data-group-new] input").fill("Mine")
    page.locator('input[name="colour_custom"]').fill("#12ab9f")  # the picker picks "Other colour"
    page.locator('input[name="icon_file"]').set_input_files(
        {"name": "gate.svg", "mimeType": "image/svg+xml", "buffer": ICON}
    )
    page.get_by_role("button", name="Save", exact=True).click()
    page.wait_for_url("**/rescue-element-types/")
    doc = RescueElementType.objects.get(league="line", name="Gate").document
    assert (doc["group"], doc["colour"]) == ("Mine", "#12ab9f")
    assert doc["icon"]["kind"] == "svg" and "<circle" in doc["icon"]["value"]
    assert "script" not in doc["icon"]["value"] and "onload" not in doc["icon"]["value"]
