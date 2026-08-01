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
``display_name``
    ``user.get_full_name() or user.email`` for authed callers; ``None``
    otherwise.
``role_label``
    Global role label — "site admin", "region admin", or ``None``. In
    tournament-scoped requests this is overridden by HOST/EDITOR
    membership when present (see Task 2).
``nav_tournament_leagues``
    List of :class:`core.models.League` objects for the current
    tournament, ordered by ``(order, name)``. Each league is decorated
    with a ``nav_stages`` attribute — a list of its stages ordered by
    ``order`` — populated via ``prefetch_related``. Empty list when no
    slug is in scope so home/accounts pages pay zero query cost.
``nav_tournament_team_count``
    Tournament-wide team count (sum across all leagues). Zero when no
    slug is in scope.
``nav_can_enter_results``
    True when the current principal may write match results on the
    current tournament (mirrors ``core.scopes.can_enter_results``).
    Gates the 'Enter result' sidebar row so users who would 403 on
    click never see it. False for anon / no-slug requests.
``nav_can_edit_tournament``
    True when the current principal may edit tournament config (mirrors
    ``core.scopes.can_edit_tournament`` -- site admin / region admin /
    HOST membership; narrower than ``nav_can_enter_results``, which also
    allows EDITOR). Gates the 'Mail' sidebar row, matching Mail's own
    ``HostRequiredMixin``. False for anon / no-slug requests.
"""

import logging
import os
import re
import subprocess
from functools import lru_cache

from django.contrib import messages
from django.contrib.messages import constants as message_constants
from django.db.models import Prefetch
from django.urls import reverse
from django.utils import timezone

from core.models import PendingToast, RegionAdmin
from core.scopes import tournaments_visible_to

logger = logging.getLogger(__name__)

# Namespaces mounted under `/t/<slug>/` whose `slug` kwarg names a
# tournament. When a future league app ships (e.g. rescue-line,
# onstage), add its namespace here so the sidebar populates on its
# pages too. Defined at import time because the mapping is static.
_TOURNAMENT_SCOPED_NAMESPACES = frozenset({"tournament", "soccer", "rescue"})


def nav(request):
    """Inject sidebar-nav context for the new Linear Light shell."""
    user = getattr(request, "user", None)
    authed = bool(user is not None and user.is_authenticated)

    if not authed:
        nav_tournaments = []
        can_create_tournament = False
        display_name = None
        role_label = None
    else:
        nav_tournaments = list(
            tournaments_visible_to(user).order_by("-start_date", "name", "id")[:10]
        )
        is_region_admin = RegionAdmin.objects.filter(user=user).exists()
        can_create_tournament = user.is_superuser or is_region_admin
        display_name = user.get_full_name() or user.email
        # Top-level role precedence: site admin > region admin > None.
        # Tournament-scoped HOST/EDITOR override is added in Task 2.
        if user.is_superuser:
            role_label = "site admin"
        elif is_region_admin:
            role_label = "region admin"
        else:
            role_label = None

    match = getattr(request, "resolver_match", None)
    current_slug = None
    if match is not None and match.namespace in _TOURNAMENT_SCOPED_NAMESPACES:
        current_slug = match.kwargs.get("slug")

    # Tournament-scoped override: HOST/EDITOR membership on *this*
    # tournament takes precedence over site/region admin labels. Only
    # runs when a slug is present in the URL, so no-scope requests pay
    # zero query cost.
    if authed and current_slug is not None:
        from core.models import TournamentMembership

        membership_role = (
            TournamentMembership.objects.filter(user=user, tournament__slug=current_slug)
            .values_list("role", flat=True)
            .first()
        )
        if membership_role is not None:
            role_label = membership_role

    nav_tournament_leagues = []
    nav_tournament_team_count = 0
    nav_can_enter_results = False
    nav_can_edit_tournament = False
    nav_my_matches_url = None
    if authed and current_slug is not None:
        from core.models import League, Stage, Team, TournamentMembership

        # Pull leagues for this tournament with their stages prefetched
        # under `nav_stages` (avoids colliding with the default related
        # manager and with any existing `stages_for_*` attributes on
        # dashboard views).
        stages_qs = Stage.objects.order_by("order")
        nav_tournament_leagues = list(
            League.objects.filter(tournament__slug=current_slug)
            .order_by("order", "name")
            # Reverse OneToOne to soccer's LeagueInspectionProfile; joined
            # here so the sidebar's per-league "Inspection" link costs no
            # extra query.
            .select_related("inspection_profile")
            .prefetch_related(Prefetch("stages", queryset=stages_qs, to_attr="nav_stages"))
        )
        for league in nav_tournament_leagues:
            league.nav_inspectable = getattr(league, "inspection_profile", None) is not None
        nav_tournament_team_count = Team.objects.filter(
            league__tournament__slug=current_slug
        ).count()
        # Gate the 'Enter result' / 'Mail' sidebar rows on can_enter_results
        # / can_edit_tournament so viewers / anon users on a public
        # tournament don't see a link that 403s on click. Rebuild both
        # predicates from already-fetched facts (user.is_superuser,
        # membership_role from above) to avoid the Tournament+scope-helper
        # queries -- the region-admin branch costs one extra query, shared
        # by both flags, and only runs when the user is a region admin at
        # all. can_edit_tournament (site/region/HOST) is strictly narrower
        # than can_enter_results (site/region/HOST/EDITOR) -- see
        # core.scopes.
        is_tournament_region_admin = False
        if is_region_admin:
            is_tournament_region_admin = RegionAdmin.objects.filter(
                user=user, region__tournaments__slug=current_slug
            ).exists()
        if (
            user.is_superuser
            or membership_role
            in {TournamentMembership.Role.HOST, TournamentMembership.Role.EDITOR}
            or is_tournament_region_admin
        ):
            nav_can_enter_results = True
        if (
            user.is_superuser
            or membership_role == TournamentMembership.Role.HOST
            or is_tournament_region_admin
        ):
            nav_can_edit_tournament = True

        from soccer.models import Referee

        is_ref = Referee.objects.filter(tournament__slug=current_slug, user=user).exists()
        if is_ref:
            nav_my_matches_url = reverse("tournament:my_matches", kwargs={"slug": current_slug})

    return {
        "nav_tournaments": nav_tournaments,
        "current_tournament_slug": current_slug,
        "can_create_tournament": can_create_tournament,
        "display_name": display_name,
        "role_label": role_label,
        "nav_tournament_leagues": nav_tournament_leagues,
        "nav_tournament_team_count": nav_tournament_team_count,
        "nav_can_enter_results": nav_can_enter_results,
        "nav_can_edit_tournament": nav_can_edit_tournament,
        "nav_my_matches_url": nav_my_matches_url,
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
    the (ordered) list of rows that THIS caller successfully won.

    Uses a per-row CAS: one filtered UPDATE per candidate on
    ``delivered_at__isnull=True``. Each UPDATE either matches 1 row
    (our claim) or 0 rows (another caller beat us). This avoids the
    partial-overlap trap of a bulk UPDATE + re-SELECT keyed on
    ``delivered_at=now``: two callers with overlapping candidate sets
    could both stamp rows with the same microsecond timestamp, and
    the re-SELECT would return rows BOTH callers' UPDATEs had
    produced together — the claim token would not be per-caller
    unique. Per-row UPDATE returns unambiguous ownership.

    Bounded to _DRAIN_BATCH_SIZE queries by construction (caller caps
    the candidate list); still one round trip per row, which is fine
    for a tens-of-rows-per-request drain and avoids the ambiguity.

    Extracted from :func:`pending_toasts` so the race is directly
    testable without a thread harness.
    """
    won_ids = []
    for pk in candidate_ids:
        claimed = PendingToast.objects.filter(pk=pk, delivered_at__isnull=True).update(
            delivered_at=now
        )
        if claimed:
            won_ids.append(pk)
    if not won_ids:
        return []
    return list(PendingToast.objects.filter(pk__in=won_ids).order_by("created_at"))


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


# ─────────────────────── deployed-commit banner ───────────────────────
# Surface the commit the running instance was built from so anyone can
# confirm at a glance what is live. In production scripts/start-web.sh
# fetches the SHA from the Portainer API and exports it as GIT_COMMIT
# (Portainer CE deletes .git after cloning, and the slim image has no
# git binary). Locally we fall back to the checked-out HEAD via git.


@lru_cache(maxsize=1)
def deployed_commit():
    """The full commit SHA the instance is running, or None.

    Cached for the process lifetime: the commit can't change without a
    redeploy, and GIT_COMMIT is exported before gunicorn forks workers.
    """
    sha = os.environ.get("GIT_COMMIT", "").strip()
    if not sha:
        try:
            sha = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                capture_output=True,
                check=True,
                text=True,
                timeout=1,
            ).stdout.strip()
        except OSError, subprocess.SubprocessError:
            return None
    sha = sha.lower()
    # Guard against a branch name / garbage in the env var or API field.
    return sha if re.fullmatch(r"[0-9a-f]{7,40}", sha) else None


def deployment_metadata(_request):
    """Expose the deployed commit SHA to every template. Empty dict (so
    the `{% if deployed_commit_short %}` guard hides the banner) when no
    commit can be resolved — e.g. a source checkout with no git."""
    sha = deployed_commit()
    if not sha:
        return {}
    return {"deployed_commit_short": sha[:7], "deployed_commit_full": sha}
