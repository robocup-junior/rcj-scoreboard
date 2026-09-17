"""Scrub referee capability tokens (`/r/<selector>.<secret>`) from log records."""

import logging
import re

_TOKEN_RE = re.compile(r"/r/[^/\s\"']+")


def _scrub(value):
    return _TOKEN_RE.sub("/r/[redacted]", value) if isinstance(value, str) else value


class RedactRefereeToken(logging.Filter):
    def filter(self, record):
        record.msg = _scrub(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_scrub(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: _scrub(v) for k, v in record.args.items()}
        return True
