"""The address this instance is served on, for links built outside a request (#184, OUT-014).

``PUBLIC_BASE_URL`` when it is set. A test instance often runs without it (a review server on
``http://localhost:8040``, a box IP), so in test mode ``SiteAddressMiddleware`` remembers the
address the pages are served on, in the shared cache, where the notifier command finds it.
The host is the one Django validated against ``ALLOWED_HOSTS``.
"""

import time
from contextvars import ContextVar

from django.conf import settings
from django.core.cache import cache

CACHE_KEY = "site-address:served"
#: A worker re-writes an unchanged address at most this often (the database cache may cull it).
REFRESH_SECONDS = 300

_written: tuple[str, float] = ("", 0.0)
_answering: ContextVar[str] = ContextVar("site_address_answering", default="")


def request_base(request) -> str:
    """``scheme://host[:port]`` of ``request``, without a trailing slash."""
    return request.build_absolute_uri("/").rstrip("/")


def served() -> str:
    """The address test-mode pages were last served on, or ``""`` before the first page."""
    return cache.get(CACHE_KEY) or ""


def answering() -> str:
    """The address of the request being answered, or ``""`` outside one or when
    ``PUBLIC_BASE_URL`` is set: for a link in a mail that a request sends."""
    return _answering.get()


def base_url(request=None) -> str:
    """``PUBLIC_BASE_URL``, else the address of ``request``, else the address the instance was
    last served on; ``""`` when none is known."""
    if settings.PUBLIC_BASE_URL:
        return settings.PUBLIC_BASE_URL
    if request is not None:
        return request_base(request)
    return served()


def remember(request) -> None:
    global _written
    address = request_base(request)
    last, at = _written
    if address == last and time.monotonic() - at < REFRESH_SECONDS:
        return
    cache.set(CACHE_KEY, address, None)
    _written = (address, time.monotonic())


def forget() -> None:
    """Drop the remembered address (tests)."""
    global _written
    cache.delete(CACHE_KEY)
    _written = ("", 0.0)


class SiteAddressMiddleware:
    """Without ``PUBLIC_BASE_URL``, keeps the address of the request being answered
    (:func:`answering`) and, in test mode, remembers it as the served one. Sits after
    ``CommonMiddleware``, which has already rejected a Host outside ``ALLOWED_HOSTS``."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if settings.PUBLIC_BASE_URL:
            return self.get_response(request)
        if settings.MAIL_TEST_MODE:
            remember(request)
        token = _answering.set(request_base(request))
        try:
            return self.get_response(request)
        finally:
            _answering.reset(token)
