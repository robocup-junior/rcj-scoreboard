"""Test-only settings.

Sets env vars **before** importing the real settings module so the
production-safety tripwires (SECRET_KEY / ALLOWED_HOSTS defaults)
don't fire during the test run. We deliberately keep DEBUG=False so
tests exercise the prod code path; only the sentinel values are
replaced.
"""

import os

# Unconditional overwrite (NOT setdefault): if a developer has the dev
# sentinel `DJANGO_SECRET_KEY=dev-unsafe-change-me` exported in their
# shell — which is exactly the case the tripwire is meant to catch in
# production — setdefault would be a no-op and the tripwire would
# abort the test suite. Tests must run even against a shell polluted
# with dev sentinels.
os.environ["DJANGO_SECRET_KEY"] = "pytest-not-a-real-secret-key"
# `testserver` is Django's default host for `django.test.Client`. We
# deliberately do NOT include `localhost` / `127.0.0.1` because the
# stricter ALLOWED_HOSTS tripwire in settings.py treats those as dev
# sentinels; their presence would abort the test suite.
os.environ["ALLOWED_HOSTS"] = "testserver"

from rcj_scoreboard.settings import *  # noqa: F403
