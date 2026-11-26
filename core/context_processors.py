"""Context processors for the app shell: sidebar nav, cross-request toasts, commit footer."""

import logging
import os
import re
import subprocess
from functools import lru_cache
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.contrib.messages import constants as message_constants
from django.db.models import Count
from django.urls import reverse
from django.utils import timezone

from core import crumbs
from core.models import (
    League,
    PendingToast,
    RegionAdmin,
    Team,
    Tournament,
    TournamentMembership,
    VolunteerRequest,
)
from core.nav_sections import SHARED_NAMESPACES, SHARED_VIEWS, resolve_section
from core.roles import Cap
from core.saved_filters import preferences
from core.scopes import (
    has_link_beyond_roles,
    is_below_committee,
    is_linked_referee,
    staff_snapshot,
    tournaments_visible_to,
    user_is_committee_anywhere,
)
from core.sports import STAGES_PREFETCH, page_sport, sport_tree
from inspection.nav import sports_holding

logger = logging.getLogger(__name__)

# URL namespaces mounted under /t/<slug>/ whose `slug` kwarg names a tournament.
_TOURNAMENT_SCOPED_NAMESPACES = frozenset(
    {"tournament", "soccer", "rescue", *SHARED_NAMESPACES, "portal"}
)

_EMPTY_NAV = {
    "nav_tournaments": [],
    "can_create_tournament": False,
    "display_name": None,
    "role_label": None,
    "nav_tournament_leagues": [],
    # The Leagues tree: one core.sports.NavSport per sport the tournament has.
    "nav_sports": [],
    # The current page sits in one of nav_sports' branches, which marks it there.
    "nav_in_sport_tree": False,
    "nav_tournament_team_count": 0,
    "nav_caps": frozenset(),
    # A staff seat here (admin, host, a role grant or a reviewer row): only they see the admin
    # sidebar (VA-01). Applicants, team contacts and the public see their own pages only.
    "nav_is_staff": False,
    # Below the committee here: the sidebar shows the Dashboard and the own-role entries only.
    "nav_low_role": False,
    # Home without the sidebar, for people below the committee everywhere.
    "nav_hide_sidebar": False,
    # Volunteer requests waiting for a decision, for the Volunteer Accounts entry (VA-02).
    "nav_request_count": 0,
    "nav_draft_count": 0,
    "nav_soccer_caps": frozenset(),
    "nav_my_matches_url": None,
    "nav_my_reviews_url": None,
    "nav_my_inspections_url": None,
    "nav_my_interviews_url": None,
    "nav_filtered_lists": frozenset(),
    # Which sidebar section the current page belongs to (core.nav_sections).
    "nav_section_key": None,
    # The topbar trail after the tournament (core.crumbs.Crumb).
    "nav_crumbs": [],
    # The soccer results desk in the topbar: never on a rescue page.
    "nav_show_results_desk": False,
}


def _shared_page_sport(request, match, league) -> str | None:
    """The sport of a documents, Cabinet, inspection or Fields & rooms page: its ``?sport=``, else
    the sport of the league its URL names (``league``, already found; a team folder: the team's
    league); None for a page about the whole tournament."""
    # A resolver match may carry no view name (a namespace-only match): no shared view then.
    view_name = getattr(match, "view_name", None)
    if match is None or (
        match.namespace not in SHARED_NAMESPACES and view_name not in SHARED_VIEWS
    ):
        return None
    sport = request.GET.get("sport") or match.kwargs.get("sport")
    if sport in League.Type.values:
        return sport
    if league is not None:
        return league.league_type
    team_pk = match.kwargs.get("team_pk")
    if not team_pk:
        return None
    return (
        Team.objects.filter(pk=team_pk, league__tournament__slug=match.kwargs.get("slug"))
        .values_list("league__league_type", flat=True)
        .first()
    )


def mail_test_mode(request):
    """The "Test mode: nothing is delivered" strip, for every signed-in user."""
    user = getattr(request, "user", None)
    return {"mail_test_mode": bool(settings.MAIL_TEST_MODE and user and user.is_authenticated)}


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


def draft_count(user, slug, snapshot) -> int:
    """Drafts in the sidebar's Mail group: hosts count every draft of the tournament, a
    committee its own; 0 for anyone who may not send mail."""
    from core.mail_models import Mailing

    if Cap.MAIL_SEND not in snapshot.caps():
        return 0
    drafts = Mailing.objects.filter(tournament__slug=slug, status=Mailing.Status.DRAFT)
    return drafts.count() if snapshot.everything else drafts.filter(created_by=user).count()


def my_inspections_url(snapshot, slug) -> str | None:
    """The sidebar's "My inspections": the Inspections tab with Due today on, for someone who
    inspects robots in a sport but configures no leagues there (the committee and host reach
    the tab through the sport's Inspection tool). One sport narrows the tab to it."""
    configuring = sports_holding(snapshot, (Cap.LEAGUE_CONFIGURE,))
    sports = [
        sport
        for sport in sports_holding(snapshot, (Cap.INSPECTION_RECORD,))
        if sport not in configuring
    ]
    if snapshot.everything or not sports:
        return None
    query = {"due": 1, **({"sport": sports[0]} if len(sports) == 1 else {})}
    return f"{reverse('inspection:hub', kwargs={'slug': slug})}?{urlencode(query)}"


def my_interviews_url(snapshot, slug) -> str | None:
    """The sidebar's "My interviews", for someone who scores interviews in a sport whose
    interviews they do not set up (the committee and host reach it through the Interviews
    tool)."""
    configuring = sports_holding(snapshot, (Cap.INTERVIEWS_CONFIGURE,))
    sports = [
        sport
        for sport in sports_holding(snapshot, (Cap.INTERVIEW_SCORE,))
        if sport not in configuring
    ]
    if snapshot.everything or not sports:
        return None
    return reverse("interviews:my_interviews", kwargs={"slug": slug})


def _tournament_context(user, slug, is_region_admin, request, match):
    """Signed-in tournament context, plus the page's league and sidebar section (both reused
    by the breadcrumb trail)."""
    membership_role = (
        TournamentMembership.objects.filter(user=user, tournament__slug=slug)
        .values_list("role", flat=True)
        .first()
    )
    leagues = list(
        League.objects.filter(tournament__slug=slug)
        .order_by("order", "name")
        .select_related("inspection_setup")
        .annotate(nav_team_count=Count("teams"))
        .prefetch_related(STAGES_PREFETCH)
    )
    current_league = crumbs.find_league(match, leagues)
    sport_filter = _shared_page_sport(request, match, current_league)
    section = resolve_section(getattr(match, "view_name", None), sport_filter)
    section_key = section.key if section else None

    # Derived from rows already fetched; only a region admin costs an extra query.
    # Mirrors the site/region-admin branch of ``core.scopes.staff_snapshot``.
    is_tournament_region_admin = (
        is_region_admin
        and RegionAdmin.objects.filter(
            user=user, region__in=Tournament.objects.filter(slug=slug).values("region")
        ).exists()
    )

    snapshot = staff_snapshot(
        user,
        slug=slug,
        is_admin=user.is_superuser or is_tournament_region_admin,
        membership_role=membership_role,
    )
    for league in leagues:
        league.nav_caps = snapshot.caps(league)
    # The public in a league (``PublicOrMemberMixin.public_in_league``); the link lookup runs
    # once, and only when some league is of a sport the caller holds no role in.
    beyond_roles = None
    for league in leagues:
        league.nav_public = False
        if not snapshot.has_role_in_sport(league.league_type):
            if beyond_roles is None:
                beyond_roles = has_link_beyond_roles(user, leagues[0].tournament_id)
            league.nav_public = not beyond_roles

    # Rows are deleted when emptied, but check the value so a stray empty row never badges.
    filtered_lists = {key for key, value in preferences(request, slug).items() if value}
    is_referee = is_linked_referee(user, slug)
    if snapshot.everything:
        # A host's snapshot skips reviewer rows, but a host may hold one.
        from documents.models import Reviewer

        is_reviewer = Reviewer.objects.filter(user=user, league__tournament__slug=slug).exists()
    else:
        is_reviewer = bool(snapshot.reviewed)
    ctx = {
        "nav_tournament_leagues": leagues,
        "nav_sports": sport_tree(
            leagues,
            slug=slug,
            view_name=getattr(match, "view_name", None),
            section_key=section_key,
            current_league=current_league,
            stage_pk=match.kwargs.get("pk"),
            caps_for=lambda sport: snapshot.caps(sport=sport),
            order=user.nav_sport_order,
            sport_filter=sport_filter,
        ),
        # Each fetched league already carries this count; avoid another count query.
        "nav_tournament_team_count": sum(league.nav_team_count for league in leagues),
        # Tournament-wide caps for the shell (sidebar, topbar): ``"mail.send" in nav_caps``.
        "nav_caps": snapshot.caps(),
        "nav_is_host": snapshot.everything,
        "nav_is_staff": snapshot.has_role,
        "nav_low_role": is_below_committee(snapshot),
        "nav_request_count": (
            VolunteerRequest.objects.filter(
                tournament__slug=slug, status=VolunteerRequest.Status.PENDING
            ).count()
            if Cap.STAFF_GRANT in snapshot.caps()
            else 0
        ),
        # Sport-wide: a scorekeeper has the results desk before the first soccer league exists.
        "nav_soccer_caps": snapshot.caps(sport=League.Type.SOCCER),
        "nav_my_matches_url": (
            reverse("tournament:my_matches", kwargs={"slug": slug}) if is_referee else None
        ),
        "nav_my_reviews_url": (
            reverse("documents:my_reviews", kwargs={"slug": slug}) if is_reviewer else None
        ),
        "nav_my_inspections_url": my_inspections_url(snapshot, slug),
        "nav_my_interviews_url": my_interviews_url(snapshot, slug),
        "nav_filtered_lists": filtered_lists,
        "nav_draft_count": draft_count(user, slug, snapshot),
    }
    ctx["nav_in_sport_tree"] = any(group.current for group in ctx["nav_sports"])
    if membership_role is not None:
        ctx["role_label"] = membership_role  # tournament role outranks site/region labels
    elif labels := snapshot.role_labels():
        # A referee who also holds a staff role is named as a referee too (W-25): the banner
        # says "referee", so the account chip must not say only "Scorekeeper".
        ctx["role_label"] = ", ".join(["Referee", *labels] if is_referee else labels)
    elif is_referee and not ctx.get("role_label"):
        ctx["role_label"] = "Referee"
    return ctx, current_league, section


def nav(request):
    """Sidebar context; tournament-scoped keys are only queried on /t/<slug>/ pages."""
    user = getattr(request, "user", None)
    slug = scoped_slug(request)
    ctx = {"current_tournament_slug": slug, **_EMPTY_NAV}
    match = getattr(request, "resolver_match", None)
    # The team portal has its own shell: it renders none of the staff sidebar or trail.
    staff_shell = slug is not None and match.namespace != "portal"
    league = None
    if user is not None and user.is_authenticated:
        is_region_admin = RegionAdmin.objects.filter(user=user).exists()
        ctx.update(_account_context(user, is_region_admin))
        if getattr(match, "view_name", None) == "core:home":
            ctx["nav_hide_sidebar"] = not user_is_committee_anywhere(user)
    if staff_shell and user is not None and user.is_authenticated:
        tournament_ctx, league, section = _tournament_context(
            user, slug, is_region_admin, request, match
        )
        ctx.update(tournament_ctx)
    else:
        if staff_shell:
            league = crumbs.find_league(match)
        section = resolve_section(
            getattr(match, "view_name", None), _shared_page_sport(request, match, league)
        )
    if section is not None:
        ctx["nav_section_key"] = section.key
    if staff_shell:
        ctx["nav_crumbs"] = crumbs.trail(
            match, section, request.path, league, user, staff=ctx["nav_is_staff"]
        )
        ctx["nav_show_results_desk"] = (
            Cap.RESULTS_ENTER in ctx["nav_soccer_caps"]
            and page_sport(league, ctx["nav_section_key"]) != League.Type.RESCUE
        )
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
