"""Test-only settings.

Sets env vars **before** importing the real settings module so the
production-safety tripwires (SECRET_KEY / ALLOWED_HOSTS defaults)
don't fire during the test run. We deliberately keep DEBUG=False so
tests exercise the prod code path; only the sentinel values are
replaced.
"""

import os

os.environ.setdefault("DJANGO_SECRET_KEY", "pytest-not-a-real-secret-key")
os.environ.setdefault("ALLOWED_HOSTS", "testserver,localhost,127.0.0.1")

from rcj_scoreboard.settings import *  # noqa: F403
