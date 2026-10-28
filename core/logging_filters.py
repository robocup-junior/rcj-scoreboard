"""Scrub capability tokens carried in URLs from log records: referee
tokens (`/r/<selector>.<secret>`), Rescue team portal tokens
(`/rescue/team/<pk>/<token>/...`) and the login link's `token=` and
`challenge=` query values. `django.request` logs the path of every
4xx/5xx response, in the message and in the `request` extra (its repr)."""

import copy
import logging
import re

_TOKEN_RES = (
    (re.compile(r"/r/[^/\s\"']+"), "/r/[redacted]"),
    (re.compile(r"(/rescue/team/\d+/)[^/\s\"']+"), r"\1[redacted]"),
    (re.compile(r"([?&](?:token|challenge)=)[^&#\s\"']+"), r"\1[redacted]"),
)


def _scrub(value):
    if not isinstance(value, str):
        return value
    for pattern, replacement in _TOKEN_RES:
        value = pattern.sub(replacement, value)
    return value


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
