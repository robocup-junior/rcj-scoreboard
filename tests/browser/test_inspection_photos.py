"""Browser checks for the in-page camera (W3-C4, IN-11): robot photos and the MAC scanner work
on any device whose browser offers camera access, with the file input as the fallback. The
fixture browser has a fake camera (--use-fake-device-for-media-stream); the scan test swaps in a
canvas stream that shows a QR code."""

import io
import json

import pytest
import segno
from playwright.sync_api import expect

from core.tests.factories import TeamFactory
from soccer.models import LeagueInspectionProfile, RobotPhoto
from soccer.tests.factories import InspectionPointFactory

MAC = "A1:B2:C3:D4:E5:F6"


@pytest.fixture(scope="session", params=["chromium", "firefox"])
def browser(request, playwright):
    """Run the camera contract sequentially in both supported desktop engines."""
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
    LeagueInspectionProfile.objects.create(league=smoke.league, robots_per_team=1)
    InspectionPointFactory(league=smoke.league)
    team = TeamFactory(league=smoke.league)
    return (
        f"/t/{smoke.tournament.slug}/leagues/{smoke.league.abbrev}"
        f"/inspection/teams/{team.pk}/robots/1/"
    )


def _open(page, context, url):
    if context.browser.browser_type.name == "chromium":
        context.grant_permissions(["camera"])
    page.goto(url)


def _take_photo_in_slot(page):
    slot = page.locator("#photo-top")
    slot.get_by_role("button", name="Take photo").click()
    expect(page.locator(".camera-overlay")).to_be_visible()
    # Opening the dialog does not mean getUserMedia has delivered its first frame yet.
    page.wait_for_function(
        """() => {
          const video = document.querySelector('.camera-overlay video');
          return video && video.videoWidth > 0 && video.readyState >= video.HAVE_CURRENT_DATA;
        }"""
    )
    page.locator(".camera-overlay").get_by_role("button", name="Take photo").click()
    expect(page.locator("#photo-top .pill.ok")).to_be_visible()
    assert RobotPhoto.objects.filter(slot="top").count() == 1


def test_take_a_photo_in_the_page_desktop(host_page, context, robot_url):
    _open(host_page, context, robot_url)
    _take_photo_in_slot(host_page)


def test_take_a_photo_in_the_page_on_a_phone(browser, live_server, smoke, robot_url):
    from django.conf import settings
    from django.test import Client

    client = Client()
    client.force_login(smoke.host)
    phone = browser.new_context(
        base_url=live_server.url,
        viewport={"width": 390, "height": 800},
        is_mobile=browser.browser_type.name == "chromium",
        has_touch=True,
        permissions=["camera"] if browser.browser_type.name == "chromium" else [],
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
    _take_photo_in_slot(page)
    phone.close()


def test_scan_a_qr_that_encodes_a_mac(host_page, context, robot_url):
    page = host_page
    buffer = io.BytesIO()
    segno.make(MAC, error="h").save(buffer, kind="png", scale=10, border=4)
    import base64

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
    _open(page, context, robot_url)
    page.get_by_role("button", name="Scan QR").first.click()
    # A ready QR frame may decode and close the overlay before the click returns.
    expect(page.locator('input[name="mac_address"]').first).to_have_value(MAC, timeout=15000)
    expect(page.locator(".camera-overlay")).to_have_count(0)


def test_no_camera_shows_the_file_input_and_the_reason(host_page, robot_url):
    page = host_page
    page.add_init_script(
        "Object.defineProperty(navigator, 'mediaDevices', {value: undefined, configurable: true});"
    )
    page.goto(robot_url)
    slot = page.locator("#photo-top")
    expect(slot.get_by_role("button", name="Take photo")).to_be_hidden()
    expect(slot.locator("[data-camera-reason]")).to_contain_text(
        "This browser cannot open the camera"
    )
    expect(slot.locator('input[type="file"][capture]')).to_have_count(1)
    expect(page.locator(".mac-scan-reason").first).to_contain_text("Scanning is not available")
