"""Browser checks for the team page camera: Take photo through the camera view (and the capture
input when no camera opens), an in-place upload of a chosen file, and the MAC scanner (which
works on any device whose browser offers camera access). The fixture browser has a fake camera
(--use-fake-device-for-media-stream); the scan test swaps in a canvas stream that shows a QR
code."""

import base64
import io
import json

import pytest
import segno
from playwright.sync_api import expect

from core.tests.factories import TeamFactory
from inspection.models import LeagueInspection, Photo
from inspection.nav import team_url
from inspection.tests.factories import InspectionPointFactory

MAC = "A1:B2:C3:D4:E5:F6"


@pytest.fixture(scope="session", params=["chromium", "firefox"])
def browser(request, playwright):
    """Run the camera contract sequentially in both supported desktop engines. Tests whose rule
    does not depend on the engine pin chromium with parametrize("browser", ["chromium"],
    indirect=True)."""
    if request.param == "chromium":
        instance = playwright.chromium.launch(
            args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"]
        )
    else:
        instance = playwright.firefox.launch(
            firefox_user_prefs={
                "media.navigator.streams.fake": True,
                "media.navigator.permission.disabled": True,
            }
        )
    yield instance
    instance.close()


@pytest.fixture
def robot_url(smoke):
    LeagueInspection.objects.create(league=smoke.league, robots_per_team=1)
    InspectionPointFactory(league=smoke.league)
    team = TeamFactory(league=smoke.league)
    return team_url(smoke.tournament.slug, team, 1)


def _open(page, context, url):
    if context.browser.browser_type.name == "chromium":
        context.grant_permissions(["camera"])
    page.goto(url)


def _png(tmp_path):
    from PIL import Image

    path = tmp_path / "robot.png"
    Image.new("RGB", (64, 48), (200, 30, 30)).save(path)
    return path


def _upload_photo(page, tmp_path):
    block = page.locator("[data-photo-block]").first
    block.locator('[data-photo-upload] input[type="file"]:not([capture])').first.set_input_files(
        str(_png(tmp_path))
    )
    thumb = block.locator("[data-photo-newest] img").first
    expect(thumb).to_be_visible()
    # Wait for the thumbnail itself, not only its <img> box. A thumbnail request still running
    # when the test ends meets the teardown's flush: its session is gone, SessionMiddleware
    # answers 400 instead of the FileResponse, and the photo file stays open until some later
    # garbage collection, which fails whichever test is running then (filterwarnings=error).
    expect(thumb).to_have_js_property("complete", True)
    expect(thumb).not_to_have_js_property("naturalWidth", 0)
    assert Photo.objects.count() == 1


@pytest.mark.parametrize("browser", ["chromium"], indirect=True)
# clause: IN-109
def test_upload_a_chosen_photo_in_place_and_with_reduced_motion_the_highlight_still_goes(
    host_page, context, robot_url, tmp_path
):
    host_page.emulate_media(reduced_motion="reduce")
    _open(host_page, context, robot_url)
    assert host_page.evaluate("matchMedia('(prefers-reduced-motion: reduce)').matches")
    _upload_photo(host_page, tmp_path)
    link = host_page.locator("[data-photo-newest] a.just-saved")
    # Played out (or run to its end now): no outline is left behind.
    shadow = link.evaluate(
        "el => { el.getAnimations().forEach((a) => a.finish());"
        " return getComputedStyle(el).boxShadow; }"
    )
    assert shadow == "none"


# clause: IN-102, IN-103, IN-109
def test_take_photo_opens_the_camera_and_the_scanner_reads_a_qr_that_encodes_a_mac(
    host_page, context, robot_url
):
    # Take photo through the camera view highlights the saved photo.
    _open(host_page, context, robot_url)
    block = host_page.locator("[data-photo-block]").first
    block.locator("[data-photo-camera]").click()
    overlay = host_page.locator(".camera-overlay")
    expect(overlay.locator("video")).not_to_have_js_property("videoWidth", 0)
    overlay.get_by_role("button", name="Take photo").click()
    expect(block.locator("[data-photo-status]")).to_have_text("Photo 1 saved.")
    link = block.locator("[data-photo-newest] a.just-saved")
    expect(link.locator("[data-photo-number]")).to_have_text("1")
    thumb = link.locator("img")
    expect(thumb).to_have_js_property("complete", True)
    expect(thumb).not_to_have_js_property("naturalWidth", 0)
    assert Photo.objects.count() == 1

    # The MAC scanner reads a QR code from a canvas stream, on a fresh page.
    page = context.new_page()
    buffer = io.BytesIO()
    segno.make(MAC, error="h").save(buffer, kind="png", scale=10, border=4)
    data_uri = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    page.add_init_script(
        """
        (() => {
          const src = CAMERA_DATA_URI;
          navigator.mediaDevices.getUserMedia = () => new Promise((resolve) => {
            const img = new Image();
            img.onload = () => {
              const canvas = document.createElement('canvas');
              canvas.width = img.width; canvas.height = img.height;
              const ctx = canvas.getContext('2d');
              const stream = canvas.captureStream(15);
              setInterval(() => ctx.drawImage(img, 0, 0), 60);
              ctx.drawImage(img, 0, 0);
              resolve(stream);
            };
            img.src = src;
          });
        })();
        """.replace("CAMERA_DATA_URI", json.dumps(data_uri))
    )
    page.goto(robot_url)
    page.get_by_role("button", name="Scan QR").first.click()
    # A ready QR frame may decode and close the overlay before the click returns.
    expect(page.locator('input[name="mac_address"]').first).to_have_value(MAC, timeout=15000)
    expect(page.locator(".camera-overlay")).to_have_count(0)


# clause: IN-102
def test_without_a_usable_camera_take_photo_uses_the_capture_input_and_the_scan_says_why(
    host_page, context, robot_url, tmp_path
):
    # getUserMedia refuses: the overlay says so, then the capture input takes the file.
    host_page.add_init_script(
        "navigator.mediaDevices.getUserMedia = () =>"
        " Promise.reject(new DOMException('blocked', 'NotAllowedError'));"
    )
    _open(host_page, context, robot_url)
    block = host_page.locator("[data-photo-block]").first
    block.locator("[data-photo-camera]").click()
    overlay = host_page.locator(".camera-overlay")
    expect(overlay).to_contain_text("Camera unavailable")
    overlay.get_by_role("button", name="Close").click()
    with host_page.expect_file_chooser() as chooser:
        block.locator("[data-photo-camera]").click()
    chooser.value.set_files(str(_png(tmp_path)))
    expect(block.locator("[data-photo-status]")).to_have_text("Photo 1 saved.")
    expect(host_page.locator(".camera-overlay")).to_have_count(0)
    thumb = block.locator("[data-photo-newest] img")
    expect(thumb).to_have_js_property("complete", True)
    expect(thumb).not_to_have_js_property("naturalWidth", 0)
    assert Photo.objects.count() == 1

    # The permission is denied: no overlay, the capture input opens at once.
    blocked = context.new_page()
    blocked.add_init_script(
        "navigator.permissions.query = () =>"
        " Promise.resolve({state: 'denied', addEventListener() {}});"
    )
    blocked.goto(robot_url)
    block = blocked.locator("[data-photo-block]").first
    with blocked.expect_file_chooser() as chooser:
        block.locator("[data-photo-camera]").click()
    expect(blocked.locator(".camera-overlay")).to_have_count(0)
    chooser.value.set_files(str(_png(tmp_path)))
    expect(block.locator("[data-photo-status]")).to_have_text("Photo 2 saved.")
    thumb = block.locator("[data-photo-newest] img")
    expect(thumb).to_have_js_property("complete", True)
    expect(thumb).not_to_have_js_property("naturalWidth", 0)

    # No camera API at all: the scan button explains why.
    none = context.new_page()
    none.add_init_script(
        "Object.defineProperty(navigator, 'mediaDevices', {value: undefined, configurable: true});"
    )
    none.goto(robot_url)
    expect(none.locator(".mac-scan-reason").first).to_contain_text("Scanning is not available")


@pytest.mark.parametrize("browser", ["chromium"], indirect=True)
def test_upload_a_chosen_photo_in_place_on_a_phone(
    browser, live_server, smoke, robot_url, tmp_path
):
    from django.conf import settings
    from django.test import Client

    client = Client()
    client.force_login(smoke.host)
    phone = browser.new_context(
        base_url=live_server.url,
        viewport={"width": 390, "height": 800},
        is_mobile=browser.browser_type.name == "chromium",
        has_touch=True,
    )
    phone.add_cookies(
        [
            {
                "name": settings.SESSION_COOKIE_NAME,
                "value": client.cookies[settings.SESSION_COOKIE_NAME].value,
                "url": live_server.url,
            }
        ]
    )
    page = phone.new_page()
    page.goto(robot_url)
    _upload_photo(page, tmp_path)
    phone.close()
