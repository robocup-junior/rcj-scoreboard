"""SSRF and safety matrix for core.ical.fetch. No network: a fake resolver and fake connections."""

import gzip
import ipaddress
import ssl

import pytest
from django.test import override_settings

from core.ical import fetch as fetch_mod
from core.ical.fetch import FeedFetchError, fetch_feed, is_public_address, mask_url, validate_url

SECRET = "https://calendar.example.org/private/SECRET-TOKEN-xyz/basic.ics"
PUBLIC_IP = "93.184.216.34"


class FakeResponse:
    def __init__(
        self, status=200, body=b"BEGIN:VCALENDAR\nEND:VCALENDAR\n", headers=None, tick=None
    ):
        self.status = status
        self._body = body
        self._pos = 0
        self._headers = headers or {}
        self._tick = tick

    def getheader(self, name, default=None):
        for key, value in self._headers.items():
            if key.lower() == name.lower():
                return value
        return default

    def read(self, n=-1):
        if self._tick:
            self._tick()
        chunk = self._body[self._pos : self._pos + n]
        self._pos += len(chunk)
        return chunk


class FakeConn:
    log = []

    def __init__(self, responses, host, ip, port):
        self._responses = responses
        self.host, self.ip, self.port = host, ip, port
        self.closed = False
        self.headers = None

    def request(self, method, target, headers=None):
        self.method, self.target, self.headers = method, target, headers or {}
        FakeConn.log.append((self.host, self.ip, self.port, target, dict(self.headers)))

    def getresponse(self):
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    def close(self):
        self.closed = True


def make_connector(*responses):
    queue = list(responses)

    def connector(host, ip, port, *, connect_timeout, read_timeout):
        return FakeConn(queue, host, ip, port)

    connector.queue = queue
    return connector


def resolver_for(mapping):
    def resolver(host, port):
        return mapping.get(host, [PUBLIC_IP])

    return resolver


@pytest.fixture(autouse=True)
def _clear_log():
    FakeConn.log.clear()


@pytest.mark.parametrize(
    "url",
    [
        "http://calendar.example.org/a.ics",
        "file:///etc/passwd",
        "ftp://calendar.example.org/a.ics",
        "gopher://calendar.example.org/",
        "https://user:pw@calendar.example.org/a.ics",
        "https://calendar.example.org:8443/a.ics",
        "https:///a.ics",
        "not a url",
        "",
    ],
)
def test_bad_urls_rejected_before_any_lookup(url):
    def boom(host, port):
        raise AssertionError("resolver must not be called")

    with pytest.raises(FeedFetchError):
        fetch_feed(url, resolver=boom, connector=make_connector())


def test_webcal_is_read_as_https():
    assert validate_url("webcal://calendar.example.org/a.ics").url.startswith("https://")


@override_settings(ICAL_ALLOWED_PORTS=(443, 8443))
def test_extra_port_allowed_when_configured():
    assert validate_url("https://cal.example.org:8443/a.ics").port == 8443


@pytest.mark.parametrize(
    "ip",
    [
        "127.0.0.1",
        "127.1.2.3",
        "10.0.0.5",
        "172.16.4.4",
        "192.168.1.1",
        "169.254.169.254",
        "100.100.100.200",
        "0.0.0.0",
        "224.0.0.1",
        "240.0.0.1",
        "::1",
        "::",
        "fe80::1",
        "fc00::1",
        "fd00:ec2::254",
        "::ffff:127.0.0.1",
        "::ffff:10.0.0.5",
        "::ffff:169.254.169.254",
        "64:ff9b::7f00:1",
        "2002:7f00:1::1",
        "ff02::1",
    ],
)
def test_non_public_addresses_refused(ip):
    assert not is_public_address(ipaddress.ip_address(ip))


@pytest.mark.parametrize("ip", [PUBLIC_IP, "8.8.8.8", "2606:2800:220:1:248:1893:25c8:1946"])
def test_public_addresses_accepted(ip):
    assert is_public_address(ipaddress.ip_address(ip))


@pytest.mark.parametrize(
    "host,answer",
    [
        ("localhost", ["127.0.0.1"]),
        ("evil.example.org", ["10.0.0.5"]),
        ("meta.example.org", ["169.254.169.254"]),
        ("v6.example.org", ["::1"]),
        ("mapped.example.org", ["::ffff:10.1.1.1"]),
        ("mixed.example.org", [PUBLIC_IP, "192.168.0.9"]),
    ],
)
def test_host_resolving_to_private_address_refused(host, answer):
    connector = make_connector(FakeResponse())
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(
            f"https://{host}/secret/path.ics?token=ABC",
            resolver=resolver_for({host: answer}),
            connector=connector,
        )
    assert err.value.code == "private_address"
    assert FakeConn.log == []  # never connected
    assert "secret" not in str(err.value) and "ABC" not in str(err.value)


@pytest.mark.parametrize("literal", ["127.0.0.1", "10.0.0.5", "169.254.169.254", "[::1]"])
def test_ip_literal_hosts_refused(literal):
    def resolver(host, port):
        return [host]  # what getaddrinfo does for a literal

    with pytest.raises(FeedFetchError):
        fetch_feed(
            f"https://{literal}/a.ics", resolver=resolver, connector=make_connector(FakeResponse())
        )
    assert FakeConn.log == []


def test_connects_to_validated_ip_and_sends_real_host():
    result = fetch_feed(
        SECRET,
        resolver=resolver_for({"calendar.example.org": [PUBLIC_IP]}),
        connector=make_connector(FakeResponse()),
    )
    assert result.status == "ok"
    host, ip, port, target, headers = FakeConn.log[0]
    assert (host, ip, port) == ("calendar.example.org", PUBLIC_IP, 443)
    assert target == "/private/SECRET-TOKEN-xyz/basic.ics"
    assert "Cookie" not in headers and "Authorization" not in headers
    assert headers["User-Agent"].startswith("rcj-scoreboard-ical")


def test_dns_change_after_validation_cannot_redirect_the_connection():
    """The resolver is asked once per hop; the connection uses what it returned then."""
    calls = []

    def flip_flop(host, port):
        calls.append(host)
        return [PUBLIC_IP] if len(calls) == 1 else ["127.0.0.1"]

    fetch_feed(SECRET, resolver=flip_flop, connector=make_connector(FakeResponse()))
    assert calls == ["calendar.example.org"]
    assert FakeConn.log[0][1] == PUBLIC_IP


def test_pinned_connection_dials_the_ip_and_verifies_the_name(monkeypatch):
    dialled = {}

    class Sock:
        def settimeout(self, t):
            dialled["read_timeout"] = t

    def fake_create(addr, timeout=None):
        dialled["addr"] = addr
        return Sock()

    class Ctx:
        def wrap_socket(self, sock, server_hostname=None):
            dialled["sni"] = server_hostname
            return sock

    monkeypatch.setattr(fetch_mod.socket, "create_connection", fake_create)
    conn = fetch_mod.PinnedHTTPSConnection(
        "calendar.example.org", PUBLIC_IP, 443, connect_timeout=5, read_timeout=10, context=Ctx()
    )
    conn.connect()
    assert dialled["addr"] == (PUBLIC_IP, 443)
    assert dialled["sni"] == "calendar.example.org"
    assert dialled["read_timeout"] == 10


def test_default_tls_context_verifies_certificates():
    ctx = fetch_mod._tls_context()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname


def test_redirect_to_private_address_refused():
    redirect = FakeResponse(302, headers={"Location": "https://internal.example.org/x.ics"})
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(
            SECRET,
            resolver=resolver_for({"internal.example.org": ["10.0.0.5"]}),
            connector=make_connector(redirect, FakeResponse()),
        )
    assert err.value.code == "private_address"
    assert len(FakeConn.log) == 1


def test_redirect_to_http_refused():
    redirect = FakeResponse(301, headers={"Location": "http://calendar.example.org/x.ics"})
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(SECRET, resolver=resolver_for({}), connector=make_connector(redirect))
    assert err.value.code == "not_https"


def test_redirect_to_literal_metadata_ip_refused():
    redirect = FakeResponse(307, headers={"Location": "https://169.254.169.254/latest/meta-data/"})

    def resolver(host, port):
        return [host] if host[0].isdigit() else [PUBLIC_IP]

    with pytest.raises(FeedFetchError):
        fetch_feed(SECRET, resolver=resolver, connector=make_connector(redirect))
    assert len(FakeConn.log) == 1


def test_relative_redirect_followed_and_conditional_headers_not_forwarded():
    redirect = FakeResponse(302, headers={"Location": "/moved/cal.ics"})
    result = fetch_feed(
        SECRET,
        etag='"abc"',
        resolver=resolver_for({}),
        connector=make_connector(redirect, FakeResponse()),
    )
    assert result.status == "ok"
    assert FakeConn.log[0][4]["If-None-Match"] == '"abc"'
    assert "If-None-Match" not in FakeConn.log[1][4]
    assert FakeConn.log[1][3] == "/moved/cal.ics"


def test_three_redirects_ok_four_refused():
    def hop(n):
        return FakeResponse(302, headers={"Location": f"https://h{n}.example.org/x.ics"})

    ok = fetch_feed(
        SECRET,
        resolver=resolver_for({}),
        connector=make_connector(hop(1), hop(2), hop(3), FakeResponse()),
    )
    assert ok.status == "ok"
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(
            SECRET,
            resolver=resolver_for({}),
            connector=make_connector(hop(1), hop(2), hop(3), hop(4), FakeResponse()),
        )
    assert err.value.code == "redirect"


@override_settings(ICAL_MAX_BYTES=1000)
def test_body_over_cap_is_an_error_not_a_partial_parse():
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(
            SECRET,
            resolver=resolver_for({}),
            connector=make_connector(FakeResponse(body=b"x" * 1001)),
        )
    assert err.value.code == "too_large"


@override_settings(ICAL_MAX_BYTES=1000)
def test_declared_content_length_over_cap_refused_early():
    resp = FakeResponse(body=b"x", headers={"Content-Length": "999999"})
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(SECRET, resolver=resolver_for({}), connector=make_connector(resp))
    assert err.value.code == "too_large"


@override_settings(ICAL_MAX_BYTES=10_000)
def test_gzip_bomb_is_an_error():
    bomb = gzip.compress(b"A" * 5_000_000)
    assert len(bomb) < 10_000  # small on the wire, huge after inflation
    resp = FakeResponse(body=bomb, headers={"Content-Encoding": "gzip"})
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(SECRET, resolver=resolver_for({}), connector=make_connector(resp))
    assert err.value.code == "too_large"


def test_gzip_body_within_cap_is_decoded():
    payload = b"BEGIN:VCALENDAR\nEND:VCALENDAR\n"
    resp = FakeResponse(body=gzip.compress(payload), headers={"Content-Encoding": "gzip"})
    assert (
        fetch_feed(SECRET, resolver=resolver_for({}), connector=make_connector(resp)).body
        == payload
    )


def test_unknown_content_encoding_refused():
    resp = FakeResponse(headers={"Content-Encoding": "br"})
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(SECRET, resolver=resolver_for({}), connector=make_connector(resp))
    assert err.value.code == "encoding"


@override_settings(ICAL_FETCH_TIMEOUT=15)
def test_slow_read_hits_the_total_deadline():
    now = [0.0]

    def clock():
        return now[0]

    def tick():
        now[0] += 6  # each read takes 6 s: the third read is past 15 s

    resp = FakeResponse(body=b"x" * 100_000, tick=tick)
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(SECRET, resolver=resolver_for({}), connector=make_connector(resp), clock=clock)
    assert err.value.code == "timeout"


def test_socket_timeout_is_a_clean_error():
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(
            SECRET, resolver=resolver_for({}), connector=make_connector(TimeoutError("slow"))
        )
    assert err.value.code == "timeout"


def test_tls_failure_is_a_clean_error():
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(
            SECRET,
            resolver=resolver_for({}),
            connector=make_connector(ssl.SSLCertVerificationError("bad cert for SECRET-TOKEN-xyz")),
        )
    assert err.value.code == "tls"
    assert "SECRET" not in str(err.value)


def test_304_is_unchanged_and_sends_conditional_headers():
    result = fetch_feed(
        SECRET,
        etag='"v1"',
        last_modified="Wed, 21 Oct 2026 07:28:00 GMT",
        resolver=resolver_for({}),
        connector=make_connector(FakeResponse(304, body=b"")),
    )
    assert result.status == "unchanged" and result.body == b""
    headers = FakeConn.log[0][4]
    assert headers["If-None-Match"] == '"v1"'
    assert headers["If-Modified-Since"] == "Wed, 21 Oct 2026 07:28:00 GMT"


def test_etag_and_last_modified_returned():
    resp = FakeResponse(headers={"ETag": '"v2"', "Last-Modified": "Thu, 22 Oct 2026 07:28:00 GMT"})
    result = fetch_feed(SECRET, resolver=resolver_for({}), connector=make_connector(resp))
    assert result.etag == '"v2"' and result.last_modified.startswith("Thu")


@pytest.mark.parametrize("status", [401, 403, 404, 410, 500, 503])
def test_http_errors_never_include_the_url(status):
    with pytest.raises(FeedFetchError) as err:
        fetch_feed(
            SECRET, resolver=resolver_for({}), connector=make_connector(FakeResponse(status))
        )
    message = str(err.value)
    assert "SECRET-TOKEN" not in message and "/private/" not in message
    assert "calendar.example.org" in message


def test_connection_closed_after_every_hop():
    redirect = FakeResponse(302, headers={"Location": "https://other.example.org/x.ics"})
    conns = []

    def connector(host, ip, port, *, connect_timeout, read_timeout):
        conn = FakeConn(queue, host, ip, port)
        conns.append(conn)
        return conn

    queue = [redirect, FakeResponse()]
    fetch_feed(SECRET, resolver=resolver_for({}), connector=connector)
    assert len(conns) == 2 and all(c.closed for c in conns)


@override_settings(PUBLIC_BASE_URL="https://scores.example.org")
def test_own_export_url_refused_as_a_loop():
    with pytest.raises(FeedFetchError) as err:
        validate_url("https://scores.example.org/ical/abcdef.ics")
    assert err.value.code == "self_loop"
    validate_url("https://calendar.example.org/ical/abcdef.ics")  # other host is fine


def test_mask_url_hides_path_and_query():
    assert mask_url(
        "https://calendar.google.com/calendar/ical/x%40y/private-SECRET/basic.ics?k=1"
    ) == ("https://calendar.google.com/…")
    assert mask_url("webcal://calendar.google.com/a") == "https://calendar.google.com/…"
    assert mask_url("") == ""
