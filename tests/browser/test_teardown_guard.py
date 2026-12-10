"""The browser teardown waits for requests the live server is still handling (#613)."""

import time


def test_the_in_flight_counter_sees_a_request_the_closed_context_abandoned(
    browser, live_server, server_inflight, monkeypatch
):
    from django.core.handlers.wsgi import WSGIHandler
    from django.db import transaction

    from core.models import Tournament

    original = WSGIHandler.get_response

    def slow(self, request):
        if request.path == "/slow-probe/":
            with transaction.atomic():
                Tournament.objects.update(name="held")  # row locks, like a session write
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
    # Closing the context aborts the browser side only; this is the state in which the old
    # teardown went on to flush the database under the running request.
    assert server_inflight.count == 1
    server_inflight.wait_idle()
    assert server_inflight.count == 0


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
