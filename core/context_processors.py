"""Template context processors for the RCJ Scoreboard UI shell.

Adds nav-related data to every request so `templates/_sidebar.html`
can render a consistent workspace-style sidebar without each view
having to inject the same context.

Exposed keys
------------
``nav_tournaments``
    QuerySet of up to 10 tournaments visible to the current principal,
    newest-first. Empty list for anonymous callers.
``current_tournament_slug``
    Slug of the currently-scoped tournament resolved from the URL
    (``/t/<slug>/...``). ``None`` when not on a tournament-scoped page.
"""

from django.contrib import messages
from django.contrib.messages import constants as message_constants
from django.utils import timezone

from core.models import PendingToast, RegionAdmin
from core.scopes import tournaments_visible_to


def nav(request):
    """Inject sidebar-nav context for the new Linear Light shell."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        nav_tournaments = []
        can_create_tournament = False
    else:
        # Newest-first, cap at 10 so the sidebar stays short. Hosts
        # running many tournaments still get a ⌘K palette path later.
        nav_tournaments = list(tournaments_visible_to(user).order_by("-start_date")[:10])
        # Region admins (or site admins) are the only principals who may
        # create tournaments. Mirrors the predicate in
        # core.scopes.can_create_tournament_in_region but without binding
        # to a specific region — the sidebar surfaces the affordance; the
        # form validates the chosen region.
        can_create_tournament = user.is_superuser or RegionAdmin.objects.filter(user=user).exists()

    match = getattr(request, "resolver_match", None)
    current_slug = None
    if match is not None:
        current_slug = match.kwargs.get("slug")

    return {
        "nav_tournaments": nav_tournaments,
        "current_tournament_slug": current_slug,
        "can_create_tournament": can_create_tournament,
    }


_LEVEL_MAP = {
    "info": message_constants.INFO,
    "success": message_constants.SUCCESS,
    "warning": message_constants.WARNING,
    "error": message_constants.ERROR,
}


def pending_toasts(request):
    """Drain undelivered :class:`core.models.PendingToast` rows for the
    authed user and push them onto ``django.contrib.messages`` so the
    existing ``base.html`` messages block renders them unchanged.

    Returns an empty dict; the work is a side effect on ``messages``.
    Anonymous / unauthed requests are no-ops before any query runs.

    Idempotent under a race: if two concurrent requests both read the
    same undelivered rows, both would render them and both would issue
    the same ``UPDATE`` — at worst a row is rendered twice, never lost.
    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}
    rows = list(
        PendingToast.objects.filter(recipient=user, delivered_at__isnull=True).order_by(
            "created_at"
        )
    )
    for row in rows:
        messages.add_message(
            request,
            _LEVEL_MAP.get(row.level, message_constants.INFO),
            row.text,
        )
    if rows:
        PendingToast.objects.filter(pk__in=[r.pk for r in rows]).update(delivered_at=timezone.now())
    return {}
