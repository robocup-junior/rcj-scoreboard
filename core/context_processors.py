"""Template context processors for the app shell: sidebar nav, cross-request
toasts and the deployed-commit footer."""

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

from core.models import League, PendingToast, RegionAdmin, Stage, Team, TournamentMembership
from core.scopes import tournaments_visible_to

logger = logging.getLogger(__name__)

# URL namespaces mounted under /t/<slug>/ whose `slug` kwarg names a tournament.
_TOURNAMENT_SCOPED_NAMESPACES = frozenset({"tournament", "soccer"})

_EMPTY_NAV = {
    "nav_tournaments": [],
    "can_create_tournament": False,
    "display_name": None,
    "role_label": None,
    "nav_tournament_leagues": [],
    "nav_tournament_team_count": 0,
    "nav_can_enter_results": False,
    "nav_my_matches_url": None,
}


def _scoped_slug(request):
    match = getattr(request, "resolver_match", None)
    if match is not None and match.namespace in _TOURNAMENT_SCOPED_NAMESPACES:
        return match.kwargs.get("slug")
    return None


def _account_context(user, is_region_admin):
    role_label = "site admin" if user.is_superuser else "region admin" if is_region_admin else None
    return {
        "nav_tournaments": list(
            tournaments_visible_to(user).order_by("-start_date", "name", "id")[:10]
        ),
        "can_create_tournament": user.is_superuser or is_region_admin,
        "display_name": user.get_full_name() or user.email,
        "role_label": role_label,
    }


def _tournament_context(user, slug, is_region_admin):
    from soccer.models import Referee

    membership_role = (
        TournamentMembership.objects.filter(user=user, tournament__slug=slug)
        .values_list("role", flat=True)
        .first()
    )
    leagues = list(
        League.objects.filter(tournament__slug=slug)
        .order_by("order", "name")
        .select_related("inspection_profile")
        .prefetch_related(
            Prefetch("stages", queryset=Stage.objects.order_by("order"), to_attr="nav_stages")
        )
    )
    for league in leagues:
        league.nav_inspectable = getattr(league, "inspection_profile", None) is not None

    # Rebuilt from facts already fetched so the sidebar gate costs no extra
    # query unless the user is a region admin.
    if user.is_superuser or membership_role in {
        TournamentMembership.Role.HOST,
        TournamentMembership.Role.EDITOR,
    }:
        can_enter_results = True
    elif is_region_admin:
        can_enter_results = RegionAdmin.objects.filter(
            user=user, region__tournaments__slug=slug
        ).exists()
    else:
        can_enter_results = False

    is_referee = Referee.objects.filter(tournament__slug=slug, user=user).exists()
    ctx = {
        "nav_tournament_leagues": leagues,
        "nav_tournament_team_count": Team.objects.filter(league__tournament__slug=slug).count(),
        "nav_can_enter_results": can_enter_results,
        "nav_my_matches_url": (
            reverse("tournament:my_matches", kwargs={"slug": slug}) if is_referee else None
        ),
    }
    if membership_role is not None:
        ctx["role_label"] = membership_role  # tournament role outranks site/region labels
    return ctx


def nav(request):
    """Sidebar context; tournament-scoped keys are only queried on /t/<slug>/ pages."""
    user = getattr(request, "user", None)
    slug = _scoped_slug(request)
    ctx = {"current_tournament_slug": slug, **_EMPTY_NAV}
    if user is None or not user.is_authenticated:
        return ctx
    is_region_admin = RegionAdmin.objects.filter(user=user).exists()
    ctx.update(_account_context(user, is_region_admin))
    if slug is not None:
        ctx.update(_tournament_context(user, slug, is_region_admin))
    return ctx


_LEVEL_MAP = {
    "info": message_constants.INFO,
    "success": message_constants.SUCCESS,
    "warning": message_constants.WARNING,
    "error": message_constants.ERROR,
}

# Excess rows stay undelivered and drain across later requests.
_DRAIN_BATCH_SIZE = 50


def _claim_pending_toasts(candidate_ids, *, now):
    """Per-row CAS (`UPDATE ... WHERE delivered_at IS NULL`) so two concurrent
    drains with overlapping candidates each win disjoint rows."""
    won_ids = [
        pk
        for pk in candidate_ids
        if PendingToast.objects.filter(pk=pk, delivered_at__isnull=True).update(delivered_at=now)
    ]
    if not won_ids:
        return []
    return list(PendingToast.objects.filter(pk__in=won_ids).order_by("created_at"))


def pending_toasts(request):
    """Drain the user's undelivered PendingToast rows into django.contrib.messages.
    At-most-once: a row claimed before a failed render is lost, acceptable for flashes."""
    user = getattr(request, "user", None)
    if user is None or not user.is_authenticated:
        return {}

    candidate_ids = list(
        PendingToast.objects.filter(recipient=user, delivered_at__isnull=True)
        .order_by("created_at")
        .values_list("pk", flat=True)[:_DRAIN_BATCH_SIZE]
    )
    for row in _claim_pending_toasts(candidate_ids, now=timezone.now()):
        level = _LEVEL_MAP.get(row.level)
        if level is None:
            # Only reachable via a pre-constraint row or a constraint regression.
            logger.error(
                "PendingToast pk=%s has unknown level %r; rendering as INFO.", row.pk, row.level
            )
            level = message_constants.INFO
        messages.add_message(request, level, row.text)
    return {}


@lru_cache(maxsize=1)
def deployed_commit():
    """Full SHA the instance runs, from GIT_COMMIT (exported by
    scripts/start-web.sh) or the local git HEAD; None when unresolvable."""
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
    return sha if re.fullmatch(r"[0-9a-f]{7,40}", sha) else None


def deployment_metadata(_request):
    sha = deployed_commit()
    if not sha:
        return {}
    return {"deployed_commit_short": sha[:7], "deployed_commit_full": sha}
