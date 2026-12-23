"""The browser teardown waits for requests the live server is still handling (#613)."""

import time

import pytest

# The tests read what the one before them recorded: they run in order on one xdist worker.
pytestmark = pytest.mark.xdist_group("teardown-guard")

# What the database flush saw: the test arms it, the wrapper below records the live server's
# in-flight count at the moment the flush (TransactionTestCase._fixture_teardown) runs.
_flush = {"inflight": None, "counts": []}


@pytest.fixture(scope="module", autouse=True)
def _record_in_flight_at_flush():
    # Module scope: a function-scoped monkeypatch is undone before transactional_db's teardown.
    from django.test import TransactionTestCase

    original = TransactionTestCase._fixture_teardown

    def recording(self):
        if _flush["inflight"] is not None:
            _flush["counts"].append(_flush["inflight"].count)
            _flush["inflight"] = None
        return original(self)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(TransactionTestCase, "_fixture_teardown", recording)
        yield


def test_a_request_the_closed_context_abandoned_is_done_before_the_flush(
    browser, live_server, server_inflight, monkeypatch
):
    from django.core.handlers.wsgi import WSGIHandler

    original = WSGIHandler.get_response

    def slow(self, request):
        if request.path == "/slow-probe/":
            time.sleep(2)
        return original(self, request)

    monkeypatch.setattr(WSGIHandler, "get_response", slow)
    ctx = browser.new_context(base_url=live_server.url)
    page = ctx.new_page()
    page.goto("/")
    page.evaluate("() => { fetch('/slow-probe/') }")
    deadline = time.monotonic() + 10
    while not server_inflight.count and time.monotonic() < deadline:
        time.sleep(0.02)
    ctx.close()
    # Closing the context aborts the browser side only. The test ends here with the request
    # still running; the fixture teardown has to wait it out before the database is flushed.
    assert server_inflight.count == 1
    _flush["inflight"] = server_inflight


def test_the_flush_found_the_live_server_idle():
    # Reads what the test above recorded at its flush, so it only means something after it.
    if _flush["inflight"] is None and not _flush["counts"]:
        pytest.skip("needs the abandoned-request test before it in the same run")
    assert _flush["counts"] == [0]


def test_a_connection_reset_while_the_body_is_read_still_counts_down(live_server, server_inflight):
    import socket
    import struct
    from urllib.parse import urlsplit

    url = urlsplit(live_server.url)
    sock = socket.create_connection((url.hostname, url.port))
    sock.sendall(b"POST /slow-probe/ HTTP/1.1\r\nHost: x\r\nContent-Length: 100000\r\n\r\npartial")
    deadline = time.monotonic() + 10
    while not server_inflight.count and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server_inflight.count == 1
    # RST instead of FIN: the server's read of the missing body fails.
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    sock.close()
    server_inflight.wait_idle(timeout=10)
    assert server_inflight.count == 0
