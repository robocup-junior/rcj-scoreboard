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

import logging

from django.contrib import messages
from django.contrib.messages import constants as message_constants
from django.utils import timezone

from core.models import PendingToast, RegionAdmin
from core.scopes import tournaments_visible_to

logger = logging.getLogger(__name__)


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


# Upper bound on the number of toasts a single request will deliver.
# Keeps the failure mode predictable if a producer goes berserk — the
# excess rows stay undelivered and drain across subsequent requests.
_DRAIN_BATCH_SIZE = 50


def _claim_pending_toasts(candidate_ids, *, now):
    """Claim undelivered rows whose pk is in ``candidate_ids``, returning
    the (ordered) list of rows that this caller successfully won.

    The claim is a filtered ``UPDATE`` on ``delivered_at__isnull=True``:
    the first caller's UPDATE wins and stamps ``delivered_at=now``;
    any concurrent caller using the same ``candidate_ids`` sees zero
    matching rows and returns an empty list. The re-SELECT matches on
    ``delivered_at=now`` so we only see rows OUR update claimed, not
    rows a third caller might have stamped with a different timestamp.

    Extracted from :func:`pending_toasts` so the claim race can be
    tested directly without a thread harness — two callers using the
    same pre-read ``candidate_ids`` will have exactly one return a
    non-empty list.
    """
    if not candidate_ids:
        return []
    claimed = PendingToast.objects.filter(pk__in=candidate_ids, delivered_at__isnull=True).update(
        delivered_at=now
    )
    if not claimed:
        return []
    return list(
        PendingToast.objects.filter(pk__in=candidate_ids, delivered_at=now).order_by("created_at")
    )


def pending_toasts(request):
    """Drain undelivered :class:`core.models.PendingToast` rows for the
    authed user and push them onto ``django.contrib.messages`` so the
    existing ``base.html`` messages block renders them unchanged.

    Returns an empty dict; the work is a side effect on ``messages``.
    Anonymous / unauthed requests are no-ops before any query runs.

    Concurrency: two requests for the same user can both read the same
    undelivered rows; :func:`_claim_pending_toasts` resolves the race
    via a filtered ``UPDATE`` on ``delivered_at__isnull=True`` — only
    one caller wins.

    At-most-once caveat: the claim happens before template render. If
    rendering fails after the claim, the row is marked delivered but
    never seen by the user. That failure mode is acceptable for flash
    notifications and documented so the loss is not silent.
    """
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}

    candidate_ids = list(
        PendingToast.objects.filter(recipient=user, delivered_at__isnull=True)
        .order_by("created_at")
        .values_list("pk", flat=True)[:_DRAIN_BATCH_SIZE]
    )
    rows = _claim_pending_toasts(candidate_ids, now=timezone.now())

    for row in rows:
        level = _LEVEL_MAP.get(row.level)
        if level is None:
            # The model has a CheckConstraint limiting ``level`` to the
            # four enum values, so reaching this branch means either a
            # pre-constraint historical row or a constraint regression.
            # Log loudly so the anomaly is visible; still render as INFO
            # so the user sees the text rather than losing it.
            logger.error(
                "PendingToast pk=%s has unknown level %r; rendering as INFO.",
                row.pk,
                row.level,
            )
            level = message_constants.INFO
        messages.add_message(request, level, row.text)
    return {}
