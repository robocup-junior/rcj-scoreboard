"""Helpers shared between tests, moved out of ``test_auth_views``."""

from sesame.utils import get_query_string

from core.views.auth import SESSION_CHALLENGE_KEY

LOGIN_URL = "/accounts/login/"


VERIFY_URL = "/accounts/login/verify/"


def _challenge(client):
    return client.session.get(SESSION_CHALLENGE_KEY)


def _verify(client, user, challenge):
    return client.get(f"{VERIFY_URL}{get_query_string(user)}&challenge={challenge}")
