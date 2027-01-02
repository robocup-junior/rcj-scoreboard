"""The key in a livestream overlay's link. OBS has no account: with the key it also gets the overlay
of a private tournament, until the last day of the tournament is over."""

from __future__ import annotations

from urllib.parse import urlencode

from django.core.signing import BadSignature, Signer
from django.utils import timezone

from core.models.hours import tournament_tz

_SIGNER = Signer(salt="soccer.overlay")


def _is_over(tournament) -> bool:
    return timezone.now().astimezone(tournament_tz(tournament)).date() > tournament.end_date


def key_for(tournament) -> str:
    """The same on every call, so a link that was copied twice is one link; "" when it is over."""
    return "" if _is_over(tournament) else _SIGNER.signature(str(tournament.pk))


def opens(key: str, tournament) -> bool:
    try:
        _SIGNER.unsign(f"{tournament.pk}:{key}")
    except BadSignature:
        return False
    return not _is_over(tournament)


def link_to(view, name: str, key: str, **kwargs) -> str:
    """The whole address of a page of the tournament of ``view``, with the key if there is one."""
    link = view.request.build_absolute_uri(view.url(name, **kwargs))
    return f"{link}?{urlencode({'key': key})}" if key else link
