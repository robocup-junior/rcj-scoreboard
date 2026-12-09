"""Playwright fixtures for the browser smoke tests (see README, "Browser smoke tests").

These run against pytest-django's ``live_server`` inside the Playwright image, driven by
``scripts/browser-tests.sh``; the default ``pytest`` run ignores this folder.
"""

import os
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

# Playwright's sync API keeps an asyncio loop running in this thread, and Django refuses ORM
# calls while one is running. The tests only touch the ORM between browser calls.
os.environ.setdefault("DJANGO_ALLOW_ASYNC_UNSAFE", "true")

ARTIFACTS = Path(os.environ.get("BROWSER_ARTIFACTS_DIR", "test-results/browser"))


CK_ID = re.compile(r"^CK-[A-Z0-9-]+-\d{2,3}$")


def pytest_configure(config):
    config.addinivalue_line(
        "markers",
        "ledger(*ids): the ledger rows (ledger/ledger.json ids, e.g. 'DO-05', 'W7-60') this "
        "test verifies; name the checklist line in the test name (test_ck_matc_07_...). "
        "scripts/ledger-coverage.py joins them",
    )
    config.addinivalue_line(
        "markers",
        "console_errors_ok(reason): the page may log console errors in this test",
    )


def pytest_collection_modifyitems(items):
    here = Path(__file__).parent
    for item in items:
        if here in Path(str(item.fspath)).parents:
            item.add_marker(pytest.mark.browser)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtest_makereport(item, call):
    report = yield
    setattr(item, f"rep_{report.when}", report)
    return report


@pytest.fixture(scope="session")
def playwright():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        yield pw


@pytest.fixture(scope="session")
def browser(playwright):
    # Share the driver with module-specific engines: two sync drivers cannot nest their loops.
    chromium = playwright.chromium.launch(
        args=["--use-fake-device-for-media-stream", "--use-fake-ui-for-media-stream"]
    )
    yield chromium
    chromium.close()


class _InFlight:
    """Counts the requests the live server is still handling (response closed = done)."""

    def __init__(self):
        self.lock = threading.Lock()
        self.count = 0

    def add(self, n):
        with self.lock:
            self.count += n

    def wait_idle(self, timeout=15):
        deadline = time.monotonic() + timeout
        while self.count:
            if time.monotonic() > deadline:
                raise AssertionError(f"{self.count} live-server request(s) still running")
            time.sleep(0.02)


class _Counted:
    def __init__(self, body, inflight):
        self._body, self._inflight, self._done = body, inflight, False

    def __iter__(self):
        return iter(self._body)

    def close(self):
        try:
            if hasattr(self._body, "close"):
                self._body.close()
        finally:
            if not self._done:
                self._done = True
                self._inflight.add(-1)


@pytest.fixture
def server_inflight(live_server, monkeypatch):
    """The live server's in-flight request counter. A request the browser abandons (page or
    context closed) keeps running on the server and would collide with the database flush that
    follows the test, so ``context`` waits for this to reach zero before the database goes."""
    from django.core.handlers.wsgi import WSGIHandler

    inflight = _InFlight()
    original = WSGIHandler.__call__

    def counted(self, environ, start_response):
        inflight.add(1)
        try:
            return _Counted(original(self, environ, start_response), inflight)
        except BaseException:
            inflight.add(-1)
            raise

    monkeypatch.setattr(WSGIHandler, "__call__", counted)
    return inflight


@pytest.fixture
def context(browser, live_server, server_inflight, request):
    # Device scale 2: checklist screenshots sit beside 2x mockup crops (sharp-images rule).
    ctx = browser.new_context(
        base_url=live_server.url,
        viewport={"width": 1280, "height": 800},
        device_scale_factor=2,
    )
    ctx.set_default_timeout(10_000)
    ctx.tracing.start(screenshots=True, snapshots=True)
    yield ctx
    failed = getattr(request.node, "rep_call", None) is not None and request.node.rep_call.failed
    name = re.sub(r"[^\w.-]+", "_", request.node.name)
    if failed:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        ctx.tracing.stop(path=ARTIFACTS / f"{name}.trace.zip")
        for i, page in enumerate(ctx.pages):
            page.screenshot(path=ARTIFACTS / f"{name}.{i}.png", full_page=True)
    else:
        ctx.tracing.stop()
    ctx.close()
    server_inflight.wait_idle()


@pytest.fixture
def page(context):
    page = context.new_page()
    page.console_errors = []
    page.on(
        "console",
        lambda m: page.console_errors.append(m.text) if m.type == "error" else None,
    )
    page.on("pageerror", lambda e: page.console_errors.append(f"uncaught: {e}"))
    yield page
    # A test can end with a request still running on the live server (a calendar reload after a
    # command, a page's own fetches after a redirect). Its transaction would deadlock with the
    # TRUNCATE that flushes the test database, so let every page go quiet before that happens.
    for open_page in context.pages:
        open_page.wait_for_load_state("networkidle")


@pytest.fixture
def smoke(db):
    """One tournament with a soccer league, a round-robin stage and three scheduled matches."""
    import datetime as dt

    from django.utils import timezone

    from core.tests.factories import FieldFactory, LeagueFactory, TournamentFactory
    from soccer.tests.factories import MatchFactory, make_soccer_stage
    from tests.helpers import make_caller

    tournament = TournamentFactory(name="Smoke Open", slug="smoke-open", is_public=False)
    league = LeagueFactory(tournament=tournament, abbrev="SMK", name="Smoke League")
    stage, _ = make_soccer_stage(league=league)
    field = FieldFactory(tournament=tournament)
    start = timezone.now().replace(minute=0, second=0, microsecond=0)
    matches = [
        MatchFactory(stage=stage, field=field, scheduled_start=start + dt.timedelta(minutes=15 * i))
        for i in range(3)
    ]
    return SimpleNamespace(
        tournament=tournament,
        league=league,
        stage=stage,
        matches=matches,
        host=make_caller("host", tournament),
    )


@pytest.fixture
def host_page(page, context, live_server, smoke):
    """``page`` already signed in as the tournament host (session cookie, no email round trip)."""
    from django.conf import settings
    from django.test import Client

    client = Client()
    client.force_login(smoke.host)
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    return page


def assert_no_console_errors(page):
    assert page.console_errors == [], f"browser console errors: {page.console_errors}"


def open_picklist(scope, inner="[data-picklist]"):
    """Open the closed pick list (``core.web.widgets.PickList``) in ``scope`` (a page or a
    locator) that holds ``inner`` (a selector such as ``'input[name="region"]'``, or a page
    locator such as ``page.get_by_label("English")``); returns its wrapper."""
    page = getattr(scope, "page", scope)
    has = page.locator(inner) if isinstance(inner, str) else inner
    pop = scope.locator("[data-pl-popover]").filter(has=has).first
    button = pop.locator("[data-pl-pop-btn]")
    if button.get_attribute("aria-expanded") != "true":
        button.click()
    return pop


@pytest.fixture(autouse=True)
def _console_errors_checked(request):
    """Every browser test ends with ``assert_no_console_errors`` on its page, unless it passed
    ``@pytest.mark.console_errors_ok("why")`` or already failed for another reason."""
    # Fetched before the test runs: it is torn down after the page, so the page is still there.
    page = request.getfixturevalue("page") if "page" in request.fixturenames else None
    yield
    if page is None:
        return
    if request.node.get_closest_marker("console_errors_ok") is not None:
        return
    report = getattr(request.node, "rep_call", None)
    if report is not None and report.failed:
        return
    assert_no_console_errors(page)


@pytest.fixture
def screenshot(page):
    """``screenshot("CK-MATC-07")`` saves ``artifacts/CK-MATC-07.png`` at device scale 2 under
    the artifacts folder (``BROWSER_ARTIFACTS_DIR``) and returns the path. ``target`` is a
    locator to crop to; default is the viewport."""

    def shoot(ck_id, target=None):
        if not CK_ID.match(ck_id):
            raise ValueError(f"{ck_id!r} is not a checklist line id (CK-<NAME>-NN)")
        folder = ARTIFACTS / "artifacts"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"{ck_id}.png"
        (target or page).screenshot(path=path)
        return path

    return shoot
