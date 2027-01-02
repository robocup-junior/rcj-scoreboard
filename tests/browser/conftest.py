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
    """Counts the requests the live server is still handling."""

    def __init__(self):
        self.lock = threading.Lock()
        self.count = 0

    def add(self, n):
        with self.lock:
            self.count += n

    def wait_idle(self, timeout=15):
        deadline = time.monotonic() + timeout
        quiet = 0
        # Idle several times in a row: a request the server accepted but has not parsed yet is
        # not counted, and shows up within a few milliseconds.
        while quiet < 8:
            if time.monotonic() > deadline:
                raise AssertionError(f"{self.count} live-server request(s) still running")
            quiet = quiet + 1 if not self.count else 0
            time.sleep(0.005)


# Rows the database keeps between tests: Django's flush recreates them with post_migrate.
_KEPT_TABLES = {"django_content_type", "auth_permission"}


def _delete_written_rows(self):
    """Replaces Django's flush after each test: it truncates all ~160 tables and then runs
    post_migrate (~340 ms); this deletes the rows of the tables that hold any (a few ms). The
    foreign keys are deferred, so one transaction may delete in any order. Sequences are not
    reset, as with the flush."""
    from django.db import connection, transaction

    tables = connection.introspection.django_table_names(only_existing=True, include_views=False)
    tables = sorted(set(tables) - _KEPT_TABLES)
    with transaction.atomic(), connection.cursor() as cursor:
        cursor.execute(" UNION ALL ".join(f"(SELECT '{t}' FROM \"{t}\" LIMIT 1)" for t in tables))
        for (table,) in cursor.fetchall():
            cursor.execute(f'DELETE FROM "{table}"')


@pytest.fixture(scope="session", autouse=True)
def _fast_flush():
    from django.test import TransactionTestCase

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(TransactionTestCase, "_fixture_teardown", _delete_written_rows)
        yield


@pytest.fixture
def server_inflight(live_server, monkeypatch):
    """The live server's in-flight request counter. A request the browser abandons (page or
    context closed) keeps running on the server and would collide with the database flush that
    follows the test, so ``context`` waits for this to reach zero before the database goes.
    Counted around ``ServerHandler.run``: its ``finally`` also covers a connection that resets
    while the handler reads the request body, where the response's ``close`` never runs."""
    from django.core.servers.basehttp import ServerHandler

    inflight = _InFlight()
    original = ServerHandler.run

    def counted(self, application):
        inflight.add(1)
        try:
            return original(self, application)
        finally:
            inflight.add(-1)

    monkeypatch.setattr(ServerHandler, "run", counted)
    return inflight


@pytest.fixture(autouse=True)
def _server_idle_at_end(server_inflight):
    """Also covers tests that open their own browser contexts instead of using ``context``."""
    yield
    server_inflight.wait_idle()


@pytest.fixture
def context(browser, live_server, server_inflight, request):
    # Device scale 2: checklist screenshots sit beside 2x mockup crops (sharp-images rule).
    ctx = browser.new_context(
        base_url=live_server.url,
        viewport={"width": 1280, "height": 800},
        device_scale_factor=2,
    )
    ctx.set_default_timeout(10_000)
    # A trace with screenshots and snapshots slows every test by about a third: opt in with
    # BROWSER_TRACE=1 to chase a failure.
    traced = os.environ.get("BROWSER_TRACE") == "1"
    if traced:
        ctx.tracing.start(screenshots=True, snapshots=True)
    ctx.requests_open = set()
    ctx.on("request", lambda r: ctx.requests_open.add(r))
    ctx.on("requestfinished", lambda r: ctx.requests_open.discard(r))
    ctx.on("requestfailed", lambda r: ctx.requests_open.discard(r))
    yield ctx
    failed = getattr(request.node, "rep_call", None) is not None and request.node.rep_call.failed
    name = re.sub(r"[^\w.-]+", "_", request.node.name)
    if failed:
        ARTIFACTS.mkdir(parents=True, exist_ok=True)
        if traced:
            ctx.tracing.stop(path=ARTIFACTS / f"{name}.trace.zip")
        for i, page in enumerate(ctx.pages):
            page.screenshot(path=ARTIFACTS / f"{name}.{i}.png", full_page=True)
            (ARTIFACTS / f"{name}.{i}.html").write_text(page.content())
    elif traced:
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
    # Let each page finish its own requests; `context` then closes it and waits until the live
    # server is idle (`server_inflight`), which is what keeps a late request from writing
    # rows after the test database is emptied.
    # Cheaper than waiting for "networkidle", which is always 500 ms of silence on top.
    # A request the page cancelled by navigating away may never report back: wait only briefly,
    # `context` waits for the server side afterwards.
    deadline = time.monotonic() + 1
    while context.requests_open and context.pages and time.monotonic() < deadline:
        context.pages[0].wait_for_timeout(10)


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
    """``page`` already signed in as the tournament host."""
    sign_in(context, live_server, smoke.host)
    return page


def sign_in(context, live_server, user):
    """Give the browser ``context`` ``user``'s session cookie (no e-mail round trip)."""
    from django.conf import settings
    from django.test import Client

    client = Client()
    client.force_login(user)
    cookie = client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )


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


@pytest.fixture
def judged(db, context, live_server):
    """A Line run (the map with two checkpoints) with the judge's page signed in."""
    from django.conf import settings
    from django.test import Client

    from rescue.tests.judge_views_helpers import JudgedRun

    world = JudgedRun(Client())
    cookie = world.client.cookies[settings.SESSION_COOKIE_NAME].value
    context.add_cookies(
        [{"name": settings.SESSION_COOKIE_NAME, "value": cookie, "url": live_server.url}]
    )
    return world


@pytest.fixture
def feed(page, monkeypatch):
    """The server's end: ``feed.say(...)`` sends the page a message."""
    from soccer.services import live_socket
    from tests.browser.live_feed import Feed

    monkeypatch.setattr(live_socket, "served", True)
    feed = Feed(page)

    def opened(ws):
        ws.on_message(lambda text: feed.sockets.append(ws))  # the pass

    page.route_web_socket(re.compile(r"/live/$"), opened)
    return feed
