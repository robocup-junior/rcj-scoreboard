"""Why a message waits, was dropped or failed, as the pages say it.

The reason is stored in English, by whoever sent the message or by the scheduler. A page shows it
in the reader's language: a fixed sentence is looked up as it is (it is marked where it is
written), one with values in it through ``WITH_VALUES``.
"""

import re

from django.utils.translation import gettext, gettext_noop

WITH_VALUES = (
    gettext_noop("Did not finish %(count)s times; giving up."),
    gettext_noop("Sending failed (attempt %(attempt)s); trying again at %(time)s UTC."),
    gettext_noop("Sending failed %(count)s times; giving up."),
    gettext_noop("Sent now by %(who)s"),
    gettext_noop("Dropped by %(who)s."),
    gettext_noop("The e-mail could not be stored (%(error)s)."),
)
_PATTERNS = [
    (text, re.compile(re.sub(r"%\\\((\w+)\\\)s", r"(?P<\1>.+)", re.escape(text))))
    for text in WITH_VALUES
]


def shown_reason(reason: str) -> str:
    for text, pattern in _PATTERNS:
        if found := pattern.fullmatch(reason):
            return gettext(text) % found.groupdict()
    return gettext(reason)
