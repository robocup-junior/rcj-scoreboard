"""``{% role_mark who %}``: the "!" after the name of a volunteer who does not meet what one of
their roles asks for (``core.people.role_shortfalls``), with the reason in a bubble
(``static/js/role_mark.js``). Nothing for a viewer who may not see the reason, so a page for
everyone may use it. ``who`` is a ``Person``, a ``Referee`` or a ``User``.
"""

from django import template
from django.utils.html import format_html

from core.mixins import TournamentScopedMixin
from core.people.role_shortfalls import RoleShortfalls
from core.scopes import staff_snapshot

register = template.Library()


def _shortfalls(context) -> RoleShortfalls | None:
    """The page's shortfalls, read once per request and tournament."""
    request, tournament = context.get("request"), context.get("tournament")
    if request is None or tournament is None:
        return None
    cache = request.__dict__.setdefault("_role_shortfalls", {})
    if tournament.pk not in cache:
        view = context.get("view")
        staff = (
            view.staff
            if isinstance(view, TournamentScopedMixin)
            else staff_snapshot(request.user, tournament)
        )
        cache[tournament.pk] = RoleShortfalls(tournament, staff)
    return cache[tournament.pk]


def _mark(text: str) -> str:
    if not text:
        return ""
    return format_html(
        ' <button type="button" class="role-mark" data-role-mark="{0}" aria-label="{0}">!</button>',
        text,
    )


@register.simple_tag(takes_context=True)
def role_mark(context, who):
    shortfalls = _shortfalls(context)
    return _mark(shortfalls.of(who)) if who and shortfalls else ""


@register.simple_tag(takes_context=True)
def role_mark_of_referee(context, pk):
    """The same for a referee known only by id (a stored referee plan)."""
    shortfalls = _shortfalls(context)
    return _mark(shortfalls.by_referee.get(pk, "")) if shortfalls else ""
