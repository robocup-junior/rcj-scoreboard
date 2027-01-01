"""The short code in the sign-in mail, for typing where the link cannot be opened.

The code belongs to the browser session that asked for it: the session holds a keyed hash of
it, bound to the session's login challenge. Tries and the "already used" mark live in the
shared cache under that challenge instead, claimed with ``cache.add``, which only one of
several simultaneous requests can win. The session cannot hold them: every request writes the
whole session back, so a parallel or replayed request would undo a count kept there.

Guessing: 5 tries per code and 5 codes an hour per address, out of 31**8 (8.5e11) codes.
"""

import secrets
import time

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.utils.crypto import salted_hmac

from core.models.joining import JOIN_CODE_ALPHABET

LENGTH = 8
MAX_TRIES = 5
VALID_SECONDS = 15 * 60
SESSION_CODE_KEY = "login_code"

# Longer than the link (``SESAME_MAX_AGE``, 1 hour) and the code are good for.
_REMEMBER_SECONDS = 2 * 60 * 60


def _hash(challenge, user, code) -> str:
    # Like the link's token, void once the account signs in or changes its password or address.
    state = [challenge, user.pk, user.password, user.last_login, user.email, code]
    return salted_hmac("core.login_code", repr(state), algorithm="sha256").hexdigest()


def _cache_key(challenge, what) -> str:
    digest = salted_hmac("core.login_code.cache", challenge, algorithm="sha256").hexdigest()
    return f"login-code:{digest}:{what}"


def new_code() -> str:
    return "".join(secrets.choice(JOIN_CODE_ALPHABET) for _ in range(LENGTH))


def remember(session, challenge, user, code) -> None:
    session[SESSION_CODE_KEY] = {
        "user": user.pk,
        "hash": _hash(challenge, user, code),
        "expires": int(time.time()) + VALID_SECONDS,
    }


def claim_sign_in(challenge) -> bool:
    """True for the one request that may sign in with ``challenge``, by link or by code."""
    return cache.add(_cache_key(challenge, "used"), 1, _REMEMBER_SECONDS)


def _claim_try(challenge) -> bool:
    return any(
        cache.add(_cache_key(challenge, f"try{n}"), 1, _REMEMBER_SECONDS) for n in range(MAX_TRIES)
    )


def redeem(session, challenge, typed):
    """The user ``typed`` signs in, or None. A right code is used up, with its link."""
    code = "".join(typed.split()).replace("-", "").upper()
    pending = session.get(SESSION_CODE_KEY)
    if len(code) != LENGTH or not set(code) <= set(JOIN_CODE_ALPHABET):
        return None  # cannot be a code, so it costs no try
    if not challenge or not pending or pending["expires"] <= time.time():
        return None
    if not _claim_try(challenge):
        return None
    user = get_user_model().objects.filter(pk=pending["user"], is_active=True).first()
    if user is None:
        return None
    if not secrets.compare_digest(pending["hash"], _hash(challenge, user, code)):
        return None
    return user if claim_sign_in(challenge) else None
