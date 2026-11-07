"""Scrub capability tokens carried in URLs from log records: referee
tokens (`/r/<selector>.<secret>`), team portal tokens
(`/team/<pk>/<token>/...`, and the old `/rescue/team/...`), calendar export links (`/ical/<token>.ics`) and the login link's `token=` and
`challenge=` query values. `django.request` logs the path of every
4xx/5xx response, in the message and in the `request` extra (its repr)."""

import copy
import logging
import re
from urllib.parse import unquote_plus

from django.conf import settings

_TOKEN_RES = (
    (re.compile(r"/r/[^/\s\"']+"), "/r/[redacted]"),
    # Not ``cabinet/team/<pk>/``: a Cabinet folder, no token.
    (re.compile(r"(?<!/cabinet)(/team/\d+/)[^/\s\"']+"), r"\1[redacted]"),
    # Calendar export links (#411): ``/ical/<token>.ics`` is a bearer URL.
    (re.compile(r"/ical/[^/\s\"']+"), "/ical/[redacted]"),
)

# A query pair; the key is matched after percent-decoding, as Django reads it, so
# ``%74oken=`` hides like ``token=``.
_QUERY_PAIR_RE = re.compile(r"([?&])([^=&#\s\"']+)=([^&#\s\"']+)")
_SECRET_QUERY_KEYS = {"token", "challenge"}


def _scrub_query_pair(match):
    prefix, key, _value = match.groups()
    secret_keys = _SECRET_QUERY_KEYS | {getattr(settings, "SESAME_TOKEN_NAME", "token")}
    if unquote_plus(key) in secret_keys:
        return f"{prefix}{key}=[redacted]"
    return match.group(0)


def _scrub(value):
    if not isinstance(value, str):
        return value
    for pattern, replacement in _TOKEN_RES:
        value = pattern.sub(replacement, value)
    return _QUERY_PAIR_RE.sub(_scrub_query_pair, value)


class RedactPathTokens(logging.Filter):
    """Return a scrubbed copy so other handlers keep the original record
    (and the real request object)."""

    def filter(self, record):
        record = copy.copy(record)
        record.msg = _scrub(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_scrub(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: _scrub(v) for k, v in record.args.items()}
        request = getattr(record, "request", None)
        if request is not None:
            record.request = _scrub(request if isinstance(request, str) else repr(request))
        return record
