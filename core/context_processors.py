"""Context processors for the app shell: sidebar nav, cross-request toasts, commit footer."""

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
from core.roles import WORK_CAPS, Cap
from core.scopes import staff_snapshot, tournaments_visible_to

logger = logging.getLogger(__name__)

# URL namespaces mounted under /t/<slug>/ whose `slug` kwarg names a tournament.
_TOURNAMENT_SCOPED_NAMESPACES = frozenset({"tournament", "soccer", "rescue"})

_EMPTY_NAV = {
    "nav_tournaments": [],
    "can_create_tournament": False,
    "display_name": None,
    "role_label": None,
    "nav_tournament_leagues": [],
    "nav_tournament_team_count": 0,
    "nav_can_enter_results": False,
    "nav_can_edit_tournament": False,
    "nav_my_matches_url": None,
    "nav_can_manage_staff": False,
    "nav_my_reviews_url": None,
    "nav_focus": False,
    "nav_show_leagues": True,
    "nav_show_teams": True,
    "nav_show_rescue": True,
    "nav_show_referees": True,
    "nav_visible_leagues": [],
}

# A rescue stage page is worth linking for these (maps, runs, schedule, scoring, setup).
_RESCUE_STAGE_CAPS = frozenset(
    {
        Cap.RESCUE_MAPS_VIEW_READY,
        Cap.SCHEDULE_VIEW,
        Cap.RESULTS_ENTER,
        Cap.LEAGUE_CONFIGURE,
    }
)


def scoped_slug(request):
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
    from rescue.models import RescueDocumentReviewer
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

    # Derived from rows already fetched; only a region admin costs an extra query.
    # Mirrors core.scopes: can_edit_tournament (site/region/HOST) is narrower than
    # can_enter_results, which also admits EDITOR.
    is_tournament_region_admin = (
        is_region_admin
        and RegionAdmin.objects.filter(user=user, region__tournaments__slug=slug).exists()
    )
    can_edit_tournament = (
        user.is_superuser
        or membership_role == TournamentMembership.Role.HOST
        or is_tournament_region_admin
    )
    can_enter_results = can_edit_tournament or membership_role == TournamentMembership.Role.EDITOR

    # Skip the reviewer lookup when the tournament has no Rescue league to review in.
    rescue_league_ids = [lg.pk for lg in leagues if lg.league_type == League.Type.RESCUE]
    snapshot = staff_snapshot(
        user,
        slug=slug,
        is_admin=user.is_superuser or is_tournament_region_admin,
        membership_role=membership_role,
        with_reviews=bool(rescue_league_ids),
    )
    for league in leagues:
        league.nav_caps = snapshot.caps(league)
    soccer_results = any(
        Cap.RESULTS_ENTER in lg.nav_caps for lg in leagues if lg.league_type == League.Type.SOCCER
    )

    is_referee = Referee.objects.filter(tournament__slug=slug, user=user).exists()
    if snapshot.everything:
        # A host's snapshot skips grants, but a host may still hold a reviewer grant.
        is_reviewer = bool(rescue_league_ids) and (
            RescueDocumentReviewer.objects.filter(user=user, league__in=rescue_league_ids).exists()
        )
    else:
        is_reviewer = bool(snapshot.reviewed)
    staff_labels = snapshot.role_labels()

    # Focus mode: role holders (staff grants, reviewers, linked referees) without host or
    # editor rights see only the pages their roles need; everyone else keeps the full
    # (public) navigation.
    focus = snapshot.scoped or (is_referee and not snapshot.everything and not snapshot.editor)
    any_caps = frozenset().union(*(lg.nav_caps for lg in leagues))
    for league in leagues:
        league.nav_visible = not focus or bool(league.nav_caps & WORK_CAPS)
        # In focus mode the league page is a setup/schedule page, so link it only then.
        league.nav_linked = not focus or bool(
            league.nav_caps & {Cap.LEAGUE_CONFIGURE, Cap.SCHEDULE_VIEW}
        )
        league.nav_rescue_stage_work = bool(league.nav_caps & _RESCUE_STAGE_CAPS)
        # A technical challenge stage only has its score sheet.
        league.nav_rescue_tc_work = bool(
            league.nav_caps & {Cap.RESULTS_ENTER, Cap.LEAGUE_CONFIGURE}
        )
    rescue_work = any(
        lg.nav_caps & WORK_CAPS for lg in leagues if lg.league_type == League.Type.RESCUE
    )
    ctx = {
        "nav_tournament_leagues": leagues,
        "nav_visible_leagues": [lg for lg in leagues if lg.nav_visible],
        "nav_tournament_team_count": Team.objects.filter(league__tournament__slug=slug).count(),
        "nav_can_enter_results": can_enter_results or soccer_results,
        "nav_can_edit_tournament": can_edit_tournament,
        "nav_can_manage_staff": Cap.STAFF_GRANT in any_caps or can_edit_tournament,
        "nav_focus": focus,
        "nav_show_leagues": not focus or Cap.LEAGUE_CONFIGURE in any_caps,
        "nav_show_teams": not focus or bool(any_caps & {Cap.LEAGUE_CONFIGURE, Cap.TEAMS_PII_VIEW}),
        "nav_show_rescue": not focus or rescue_work,
        "nav_show_referees": not focus or Cap.REFEREES_MANAGE in any_caps,
        "nav_my_matches_url": (
            reverse("tournament:my_matches", kwargs={"slug": slug}) if is_referee else None
        ),
        "nav_my_reviews_url": (
            reverse("rescue:my_reviews", kwargs={"slug": slug}) if is_reviewer else None
        ),
    }
    if membership_role is not None:
        ctx["role_label"] = membership_role  # tournament role outranks site/region labels
    elif staff_labels:
        ctx["role_label"] = ", ".join(staff_labels)
    return ctx


def nav(request):
    """Sidebar context; tournament-scoped keys are only queried on /t/<slug>/ pages."""
    user = getattr(request, "user", None)
    slug = scoped_slug(request)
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
    """Per-row CAS (``UPDATE ... WHERE delivered_at IS NULL``): overlapping drains win disjoint rows."""
    won_ids = [
        pk
        for pk in candidate_ids
        if PendingToast.objects.filter(pk=pk, delivered_at__isnull=True).update(delivered_at=now)
    ]
    if not won_ids:
        return []
    return list(PendingToast.objects.filter(pk__in=won_ids).order_by("created_at"))


def pending_toasts(request):
    """Drain undelivered PendingToasts into messages; at-most-once (a failed render loses them)."""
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
    """Deployed SHA from ``GIT_COMMIT`` (set by scripts/start-web.sh) or git HEAD, else None."""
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
