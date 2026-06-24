"""Logging filter that scrubs referee capability tokens from log records.

The App Link path is /r/<selector>.<secret>; the secret must never persist
in application logs. Proxy/gunicorn access logs are redacted separately at
deploy time (kind:ops); this covers Django's own loggers.
"""

import logging
import re

_TOKEN_RE = re.compile(r"/r/[^/\s\"']+")
_REPLACEMENT = "/r/[redacted]"


def _scrub(value):
    return _TOKEN_RE.sub(_REPLACEMENT, value) if isinstance(value, str) else value


class RedactRefereeToken(logging.Filter):
    def filter(self, record):
        if isinstance(record.msg, str):
            record.msg = _scrub(record.msg)
        if isinstance(record.args, tuple):
            record.args = tuple(_scrub(a) for a in record.args)
        elif isinstance(record.args, dict):
            record.args = {k: _scrub(v) for k, v in record.args.items()}
        return True
