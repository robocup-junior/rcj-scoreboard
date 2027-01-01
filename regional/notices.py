"""Telling people of a region what happened to them, on their next page."""

from core.models import PendingToast


def tell(users, text: str, level=PendingToast.Level.INFO, *, by=None) -> None:
    """A toast each of ``users`` sees on their next page. ``by`` did the thing and is told
    by the page that saved it, so gets no toast."""
    PendingToast.objects.bulk_create(
        PendingToast(recipient=user, level=level, text=text) for user in users if user != by
    )
