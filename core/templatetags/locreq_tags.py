"""Numbers and save tokens on the venue requirements pages."""

from django import template

from core import concurrency
from core.locreq import text

register = template.Library()


@register.filter
def plain(number) -> str:
    return text.plain(number)


@register.filter
def amount(number, unit: str = "") -> str:
    return text.amount(number, unit)


@register.filter
def save_token(obj) -> str:
    """The token a small form posts back for ``obj``; blank when there is no row yet."""
    return (concurrency.token_for(obj) if obj else "") or ""
