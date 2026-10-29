"""Safe fetching of a host-supplied iCal URL (#411).

The server fetches an address a host typed in, so this is an SSRF surface. Rules, all enforced here:

* ``https`` only (``webcal://`` is rewritten), port 443 unless ``ICAL_ALLOWED_PORTS`` says more,
  no user info in the URL.
* The host is resolved and EVERY answer must be a public address (no loopback, private,
  link-local, multicast, reserved, carrier-grade NAT or metadata ranges; IPv4-mapped, 6to4 and
  NAT64 forms are unwrapped and re-checked). The request is then sent to the validated address
  itself (the TLS handshake still uses the real host name for SNI and certificate checks), so a
  DNS answer that changes afterwards cannot redirect it.
* At most ``ICAL_MAX_REDIRECTS`` redirects, each one validated again from scratch.
* Time caps (connect, read, and the whole fetch) and a byte cap on the body AFTER decompression.
* No cookies, no credentials, a fixed ``User-Agent``.
* Nothing raised or returned from here contains the URL: the URL is a secret (a calendar's
  "secret address" works as a password), so errors name the host only.

Tests never touch the network: ``fetch_feed`` takes a ``resolver`` and a ``connector``.
"""

from __future__ import annotations

import http.client
import ipaddress
import socket
import ssl
import time
import zlib
from dataclasses import dataclass
from urllib.parse import SplitResult, urljoin, urlsplit, urlunsplit

from django.conf import settings

USER_AGENT = "rcj-scoreboard-ical/1.0 (+calendar import)"
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CHUNK = 16 * 1024

# Ranges that Python's ``is_global`` already refuses but that deserve to be named (and kept even
# if a future Python changes the table): cloud metadata services.
_METADATA_NETWORKS = tuple(
    ipaddress.ip_network(n)
    for n in (
        "169.254.0.0/16",  # AWS / GCP / Azure / OpenStack link-local metadata
        "100.64.0.0/10",  # carrier-grade NAT (Alibaba metadata 100.100.100.200 lives here)
        "fd00:ec2::/32",  # AWS IPv6 metadata
        "192.0.0.0/24",
        "198.18.0.0/15",
    )
)


class FeedFetchError(Exception):
    """A fetch failed. ``str()`` is safe to show to hosts and to log: it never holds the URL."""

    def __init__(self, message: str, *, host: str = "", code: str = "error"):
        super().__init__(message)
        self.host = host
        self.code = code


@dataclass(frozen=True)
class FetchResult:
    status: str  # "ok" or "unchanged"
    body: bytes = b""
    etag: str = ""
    last_modified: str = ""
    host: str = ""


@dataclass(frozen=True)
class FeedUrl:
    """A validated feed URL. ``url`` is the secret; never log or display it."""

    url: str
    host: str
    port: int
    target: str  # path + query, as sent in the request line


# --- URL checks -----------------------------------------------------------------------------


def normalise_url(raw: str) -> str:
    """``webcal://`` becomes ``https://``; surrounding whitespace goes. Nothing else changes."""
    url = (raw or "").strip()
    if url.lower().startswith("webcals://"):
        url = "https://" + url[len("webcals://") :]
    elif url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://") :]
    return url


def host_label(url: str) -> str:
    """The host name only, for messages and masking. Empty when unparseable."""
    try:
        return urlsplit(normalise_url(url)).hostname or ""
    except ValueError:
        return ""


def mask_url(url: str) -> str:
    """``https://calendar.google.com/…``: scheme and host, never the secret path or query."""
    host = host_label(url)
    return f"https://{host}/…" if host else ""


def _is_own_site(host: str, path: str) -> bool:
    base = getattr(settings, "PUBLIC_BASE_URL", "") or ""
    if not base:
        return False
    own = urlsplit(base)
    return bool(own.hostname) and host.lower() == own.hostname.lower() and "/ical/" in path


def validate_url(raw: str) -> FeedUrl:
    """Check scheme, port, user info and the self-loop rule. Does not resolve the host."""
    url = normalise_url(raw)
    try:
        parts: SplitResult = urlsplit(url)
        port = parts.port
    except ValueError:
        raise FeedFetchError("That is not a valid web address.", code="invalid_url") from None
    host = (parts.hostname or "").lower().rstrip(".")
    if parts.scheme.lower() != "https":
        raise FeedFetchError(
            "Only https:// calendar addresses are accepted (webcal:// is read as https://).",
            host=host,
            code="not_https",
        )
    if not host:
        raise FeedFetchError("That address has no host name.", code="invalid_url")
    if parts.username is not None or parts.password is not None:
        raise FeedFetchError(
            "Addresses with a user name or password are not supported.", host=host, code="userinfo"
        )
    port = port or 443
    if port not in getattr(settings, "ICAL_ALLOWED_PORTS", (443,)):
        raise FeedFetchError(
            f"Port {port} is not allowed for calendar feeds.", host=host, code="port"
        )
    if _is_own_site(host, parts.path):
        raise FeedFetchError(
            "That address is this site's own calendar export; importing it would loop.",
            host=host,
            code="self_loop",
        )
    target = urlunsplit(("", "", parts.path or "/", parts.query, ""))
    return FeedUrl(
        url=urlunsplit((parts.scheme.lower(), parts.netloc, parts.path, parts.query, "")),
        host=host,
        port=port,
        target=target,
    )


# --- address checks -------------------------------------------------------------------------


def _embedded_v4(ip: ipaddress.IPv6Address) -> ipaddress.IPv4Address | None:
    if ip.ipv4_mapped:
        return ip.ipv4_mapped
    if ip.sixtofour:
        return ip.sixtofour
    if ip in ipaddress.ip_network("64:ff9b::/96"):  # NAT64: the last 32 bits are the IPv4 host
        return ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
    if ip.teredo:
        return ip.teredo[1]
    return None


def is_public_address(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """True only for an address that is routable on the public internet."""
    if isinstance(ip, ipaddress.IPv6Address):
        inner = _embedded_v4(ip)
        if inner is not None and not is_public_address(inner):
            return False
    if (
        ip.is_loopback
        or ip.is_private
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
        or not ip.is_global
    ):
        return False
    return not any(ip in net for net in _METADATA_NETWORKS if net.version == ip.version)


def default_resolver(host: str, port: int) -> list[str]:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror, UnicodeError, OSError:
        raise FeedFetchError(f"Could not find the host {host}.", host=host, code="dns") from None
    return list(dict.fromkeys(info[4][0] for info in infos))


def resolve_public(feed_url: FeedUrl, resolver) -> str:
    """Resolve and validate. Every returned address must be public, or the host is refused (a
    host that mixes a public and a private answer is how rebinding tricks start). Returns the
    address to connect to."""
    try:
        answers = resolver(feed_url.host, feed_url.port)
    except FeedFetchError:
        raise
    except OSError:
        raise FeedFetchError(
            f"Could not find the host {feed_url.host}.", host=feed_url.host, code="dns"
        ) from None
    if not answers:
        raise FeedFetchError(
            f"Could not find the host {feed_url.host}.", host=feed_url.host, code="dns"
        )
    parsed = []
    for answer in answers:
        try:
            ip = ipaddress.ip_address(str(answer).split("%", 1)[0])
        except ValueError:
            raise FeedFetchError(
                f"The host {feed_url.host} gave an unusable address.",
                host=feed_url.host,
                code="dns",
            ) from None
        if not is_public_address(ip):
            raise FeedFetchError(
                f"The host {feed_url.host} points to a private or reserved address, "
                "which is not allowed.",
                host=feed_url.host,
                code="private_address",
            )
        parsed.append(ip)
    return str(parsed[0])


# --- connection -----------------------------------------------------------------------------


class PinnedHTTPSConnection(http.client.HTTPSConnection):
    """Connects to a pre-validated IP while keeping the real host name for ``Host``, SNI and
    certificate verification."""

    def __init__(self, host, ip, port, *, connect_timeout, read_timeout, context=None):
        super().__init__(host, port, timeout=connect_timeout, context=context or _tls_context())
        self._pinned_ip = ip
        self._read_timeout = read_timeout

    def connect(self):
        sock = socket.create_connection((self._pinned_ip, self.port), timeout=self.timeout)
        sock.settimeout(self._read_timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _tls_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def default_connector(host, ip, port, *, connect_timeout, read_timeout):
    return PinnedHTTPSConnection(
        host, ip, port, connect_timeout=connect_timeout, read_timeout=read_timeout
    )


# --- fetching -------------------------------------------------------------------------------


def _read_body(response, *, max_bytes: int, deadline: float, clock, host: str) -> bytes:
    encoding = (response.getheader("Content-Encoding") or "").strip().lower()
    if encoding in ("", "identity"):
        decoder = None
    elif encoding in ("gzip", "x-gzip"):
        decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    elif encoding == "deflate":
        decoder = zlib.decompressobj()
    else:
        raise FeedFetchError(
            "The calendar uses an unsupported encoding.", host=host, code="encoding"
        )
    declared = response.getheader("Content-Length")
    if declared and declared.isdigit() and decoder is None and int(declared) > max_bytes:
        raise FeedFetchError("The calendar is too large.", host=host, code="too_large")
    out = bytearray()
    while True:
        if clock() > deadline:
            raise FeedFetchError(
                "The calendar took too long to download.", host=host, code="timeout"
            )
        chunk = response.read(_CHUNK)
        if not chunk:
            break
        if decoder is None:
            out += chunk
        else:
            # Cap the OUTPUT of every decompression step: a small gzip can expand enormously.
            data = chunk
            while data:
                try:
                    out += decoder.decompress(data, max_bytes + 1 - len(out))
                except zlib.error:
                    raise FeedFetchError(
                        "The calendar could not be decompressed.", host=host, code="encoding"
                    ) from None
                data = decoder.unconsumed_tail
                if len(out) > max_bytes:
                    break
        if len(out) > max_bytes:
            raise FeedFetchError("The calendar is too large.", host=host, code="too_large")
    if decoder is not None:
        try:
            out += decoder.flush(max(max_bytes + 1 - len(out), 1))
        except zlib.error:
            raise FeedFetchError(
                "The calendar could not be decompressed.", host=host, code="encoding"
            ) from None
        if len(out) > max_bytes:
            raise FeedFetchError("The calendar is too large.", host=host, code="too_large")
    return bytes(out)


def fetch_feed(
    raw_url: str,
    *,
    etag: str = "",
    last_modified: str = "",
    resolver=None,
    connector=None,
    clock=time.monotonic,
) -> FetchResult:
    """GET the feed safely. Raises ``FeedFetchError`` (never carrying the URL) on any problem.

    ``etag`` / ``last_modified`` make the request conditional; a 304 returns status
    ``"unchanged"`` with an empty body.
    """
    resolver = resolver or default_resolver
    connector = connector or default_connector
    max_bytes = settings.ICAL_MAX_BYTES
    deadline = clock() + settings.ICAL_FETCH_TIMEOUT
    feed_url = validate_url(raw_url)
    first_host = feed_url.host
    hops = 0
    while True:
        ip = resolve_public(feed_url, resolver)
        headers = {
            "User-Agent": USER_AGENT,
            "Accept": "text/calendar, text/plain;q=0.5, */*;q=0.1",
            "Accept-Encoding": "gzip",
            "Connection": "close",
        }
        if etag and hops == 0:
            headers["If-None-Match"] = etag
        if last_modified and hops == 0:
            headers["If-Modified-Since"] = last_modified
        conn = connector(
            feed_url.host,
            ip,
            feed_url.port,
            connect_timeout=settings.ICAL_CONNECT_TIMEOUT,
            read_timeout=settings.ICAL_READ_TIMEOUT,
        )
        try:
            try:
                conn.request("GET", feed_url.target, headers=headers)
                response = conn.getresponse()
            except ssl.SSLError:
                raise FeedFetchError(
                    f"The secure connection to {feed_url.host} failed (certificate or TLS error).",
                    host=feed_url.host,
                    code="tls",
                ) from None
            except TimeoutError:
                raise FeedFetchError(
                    f"{feed_url.host} did not answer in time.", host=feed_url.host, code="timeout"
                ) from None
            except OSError, http.client.HTTPException:
                raise FeedFetchError(
                    f"Could not connect to {feed_url.host}.", host=feed_url.host, code="connect"
                ) from None
            status = response.status
            if status == 304:
                return FetchResult(status="unchanged", host=first_host)
            if status in _REDIRECT_STATUSES:
                location = response.getheader("Location")
                if not location:
                    raise FeedFetchError(
                        f"{feed_url.host} sent a redirect without a target.",
                        host=feed_url.host,
                        code="redirect",
                    )
                hops += 1
                if hops > settings.ICAL_MAX_REDIRECTS:
                    raise FeedFetchError(
                        "The calendar address redirects too many times.",
                        host=feed_url.host,
                        code="redirect",
                    )
                # Re-validated from scratch (https only, port, resolution) on the next pass.
                feed_url = validate_url(urljoin(feed_url.url, location))
                continue
            if status != 200:
                raise FeedFetchError(
                    f"{feed_url.host} answered with HTTP {status}.",
                    host=feed_url.host,
                    code="http_status",
                )
            try:
                body = _read_body(
                    response,
                    max_bytes=max_bytes,
                    deadline=deadline,
                    clock=clock,
                    host=feed_url.host,
                )
            except TimeoutError:
                raise FeedFetchError(
                    "The calendar took too long to download.", host=feed_url.host, code="timeout"
                ) from None
            except OSError, http.client.HTTPException:
                raise FeedFetchError(
                    f"The download from {feed_url.host} was interrupted.",
                    host=feed_url.host,
                    code="connect",
                ) from None
            return FetchResult(
                status="ok",
                body=body,
                etag=(response.getheader("ETag") or "")[:200],
                last_modified=(response.getheader("Last-Modified") or "")[:100],
                host=first_host,
            )
        finally:
            conn.close()
