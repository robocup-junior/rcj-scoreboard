"""Applications sent without signing in, until the mailed link confirms the address.

One is no ``Person``: no list, count or export of volunteers shows it, and the organizers are not
told. Opening the link sends it (``core.views.apply_confirm``); one that is not confirmed is
deleted after ``KEPT``.
"""

import hashlib
import secrets
from datetime import timedelta

from django.utils import timezone

from core.people.approval_models import UnconfirmedApplication

KEPT_DAYS = 3
KEPT = timedelta(days=KEPT_DAYS)


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def keep_unconfirmed(tournament, *, email, data, join_link=None) -> tuple:
    """Keep the posted form (a ``QueryDict``); returns the row and the token for its link. A
    field with a NUL character is none of the form's, and the database cannot store it."""
    token = secrets.token_urlsafe(32)
    kept = UnconfirmedApplication.objects.create(
        tournament=tournament,
        join_link=join_link,
        email=email,
        token_hash=token_hash(token),
        data={
            name: values
            for name, values in data.lists()
            if name != "csrfmiddlewaretoken" and "\0" not in "".join([name, *values])
        },
    )
    return kept, token


def unconfirmed_by_token(token: str) -> UnconfirmedApplication | None:
    """The application a link still confirms; None for a used, expired or unknown link."""
    return (
        UnconfirmedApplication.objects.filter(
            token_hash=token_hash(token), created_at__gt=timezone.now() - KEPT
        )
        .select_related("tournament", "join_link")
        .first()
    )


def delete_expired(now) -> None:
    UnconfirmedApplication.objects.filter(created_at__lte=now - KEPT).delete()
