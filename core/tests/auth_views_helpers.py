"""Helpers for signing in by e-mail in tests."""

import re

from django.core import mail

LOGIN_URL = "/accounts/login/"
SENT_URL = "/accounts/login/sent/"


def mailed_link():
    """The sign-in link in the last mail, without its host."""
    return re.search(r"https?://[^/]+(/accounts/login/verify/\S+)", mail.outbox[-1].body)[1]


def mailed_code():
    """The code, on a line of its own in the last mail."""
    return re.search(r"^[A-Z]{4}-[A-Z]{4}$", mail.outbox[-1].body, re.MULTILINE)[0]
