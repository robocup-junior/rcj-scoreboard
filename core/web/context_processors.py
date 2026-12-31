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
from django.db.models import Count, Exists, OuterRef, Subquery
from django.urls import reverse
from django.utils import timezone

from core.enquiries.access import site_waiting_count, waiting_count
from core.models import (
    League,
    PendingToast,
    RegionAdmin,
    Team,
    Tournament,
    TournamentMembership,
)
from core.people.applications import OPEN, UNDECIDED, decidable_count
from core.people.approval_models import ApprovalMode
from core.people.approvers import is_exec, loc_regions
from core.people.messages import committee_sports, emails_by_role
from core.people.models import Person
from core.people.onsite import checks_in
from core.people.profile import profile_of
from core.people.role_edit import opens_roles_page
from core.people.seats import JUDGE
from core.people.visa_letters import to_send_count
from core.people.visa_models import VisaLetter, VisaLettersBy
from core.roles import Cap
from core.scopes import (
    has_link_beyond_roles,
    is_below_committee,
    is_linked_referee,
    staff_snapshot,
    tournaments_visible_to,
    user_is_committee_anywhere,
)
from core.sports import STAGES_PREFETCH, page_sport, sport_tree
from core.web import crumbs
from core.web.nav import jump_target
from core.web.nav_sections import SHARED_NAMESPACES, SHARED_VIEWS, resolve_section
from core.web.saved_filters import PINS, preferences
from inspection.nav import sports_holding

logger = logging.getLogger(__name__)

# URL namespaces mounted under /t/<slug>/ whose `slug` kwarg names a tournament.
_TOURNAMENT_SCOPED_NAMESPACES = frozenset(
    {"tournament", "soccer", "rescue", "onstage", *SHARED_NAMESPACES, "portal"}
)

_EMPTY_NAV = {
    "nav_tournaments": [],
    "can_create_tournament": False,
    "display_name": None,
    "nav_tournament_leagues": [],
    # Called by the sidebar, for a site admin outside a tournament only.
    "nav_question_count": site_waiting_count,
    # The Leagues tree: one core.sports.NavSport per sport the tournament has.
    "nav_sports": [],
    # The current page sits in one of nav_sports' branches, which marks it there.
    "nav_in_sport_tree": False,
    "nav_tournament_team_count": 0,
    "nav_caps": frozenset(),
    # A staff seat here (admin, host, a role grant or a reviewer row): only they see the admin
    # sidebar (VA-01). Applicants, team contacts and the public see their own pages only.
    "nav_is_staff": False,
    # The People group's nested pages the caller may open (people_links), and how many
    # volunteer applications wait for the caller's decision (VA-02).
    "nav_people": [],
    "nav_check_in": False,  # the page Check-in (core.views.onsite)
    "nav_is_loc": False,
    "nav_email_volunteers": False,  # the page Email volunteers (core.views.volunteer_message)
    "nav_application_count": 0,
    # Below the committee here: the sidebar shows the Dashboard and the own-role entries only.
    "nav_low_role": False,
    # Home without the sidebar, for people below the committee everywhere.
    "nav_hide_sidebar": False,
    "nav_draft_count": 0,
    # Enquiries the caller sees that wait for an answer (core.enquiries.access).
    "nav_enquiry_count": 0,
    "nav_soccer_caps": frozenset(),
    "nav_my_matches_url": None,
    "nav_my_reviews_url": None,
    "nav_my_inspections_url": None,
    "nav_my_interviews_url": None,
    "nav_my_application_url": None,
    "nav_filtered_lists": frozenset(),
    # Which sidebar section the current page belongs to (core.web.nav_sections).
    "nav_section_key": None,
    # The topbar trail after the tournament (core.web.crumbs.Crumb).
    "nav_crumbs": [],
    # The soccer results desk in the topbar: never on a rescue page.
    "nav_show_results_desk": False,
    "nav_jump_runs": False,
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


def sidebar_name(user) -> str:
    """The person's name when they keep a profile, else the email address they sign in with."""
    name = user.get_full_name()
    return name if name and profile_of(user) else user.email


def _account_context(user, is_region_admin, request):
    return {
        "nav_tournaments": list(
            tournaments_visible_to(user, request).order_by("-start_date", "name", "id")[:10]
        ),
        "can_create_tournament": user.is_superuser or is_region_admin,
        "display_name": sidebar_name(user),
    }


def draft_count(user, slug, snapshot) -> int:
    """Drafts in the sidebar's Mail group: hosts count every draft of the tournament, a
    committee its own; 0 for anyone who may not send mail."""
    from core.mail.models import Mailing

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


_PEOPLE_CAPS = frozenset({Cap.STAFF_GRANT, Cap.VOLUNTEERS_MANAGE, Cap.TOURNAMENT_VOLUNTEERS_MANAGE})


def people_links(
    snapshot,
    slug,
    view_name,
    application_count,
    *,
    slot_manager=False,
    applications_open=False,
    international=False,
    loc=False,
    loc_places=False,
    accommodation=False,
    visa_letters: int | None = None,
) -> list[dict]:
    """The sidebar's People group: label, url, active flag and badge of each nested page the
    caller may open, in order; the group links to the first. Everyone is a sport committee's too
    (scoped to its sport, ``core.views.people``); Join links (the same gate as its page) is
    organizers'; Roles is organizers' and any league committee's (``opens_roles_page``), the gate
    of the page. Groups is for whoever fills a volunteer group: those who manage all volunteers,
    the ``loc`` of a region (``loc_places``) and the league committees. The ``loc`` reads Volunteer applications too.
    Volunteers of a ``slot_manager`` tournament apply there: Volunteer
    applications stays while applications from before still wait or are on the waiting list
    (``applications_open``, Ruling AV), else it leads organizers to its Settings tab (past
    tournaments) and is gone for the rest. Such a
    tournament serves no join links (Ruling BA): there is no Join links item, and its page is
    only a notice. Registration is for the organizers of an ``international`` event
    (``core.people.registration.works_cases``). Accommodation is for those who manage all
    volunteers and, while the tournament offers beds (``accommodation``), the ``loc``
    (``core.people.accommodation.confirms_beds``). Visa letters is there while the organizers send
    them; ``visa_letters`` is how many are still to send, ``None`` without the page."""
    caps = snapshot.caps()
    if not caps & _PEOPLE_CAPS and not loc:
        return []
    # (label, url name, other pages of the tournament namespace it is active on)
    items = []
    if Cap.VOLUNTEERS_MANAGE in caps:
        items.append(("Everyone", "people", ("person_", "people_import")))
    applications = ("application",)
    if (loc or Cap.STAFF_GRANT in caps) and (not slot_manager or applications_open):
        items.append(("Volunteer applications", "applications", applications))
    elif slot_manager and Cap.TOURNAMENT_VOLUNTEERS_MANAGE in caps:
        items.append(("Volunteer applications", "applications_settings", applications))
    if loc_places or Cap.VOLUNTEERS_MANAGE in caps:
        items.append(("Groups", "volunteer_groups", ()))
    if Cap.TOURNAMENT_SETTINGS in caps and not slot_manager:
        items.append(("Join links", "join_links", ("join_link_",)))
    if opens_roles_page(snapshot):
        items.append(("Roles", "roles", ("role", "qualification")))
    if (loc and accommodation) or Cap.TOURNAMENT_VOLUNTEERS_MANAGE in caps:
        items.append(("Accommodation", "accommodation", ("accommodation_",)))
    if international and Cap.TOURNAMENT_SETTINGS in caps:
        items.append(("Registration", "registration", ("registration_",)))
    if visa_letters is not None:
        items.append(("Visa letters", "visa_letters", ("visa_letters_",)))
    badges = {
        "applications": (application_count, "Waiting for approval"),
        "visa_letters": (visa_letters, "Visa letters to send"),
    }
    namespace, _, page = (view_name or "").rpartition(":")
    return [
        {
            "label": label,
            "url": reverse(f"tournament:{name}", kwargs={"slug": slug}),
            "active": namespace == "tournament" and (page.startswith(others) or page == name),
            "badge": badges.get(name, (0, ""))[0],
            "badge_title": badges.get(name, (0, ""))[1],
        }
        for label, name, others in items
    ]


def opens_check_in(caps, loc, checkin, vouchers, dietary, *, by_role) -> bool:
    """Whether the sidebar has Check-in: for the league committees while the tournament checks
    volunteers in or hands out food vouchers; for the ``loc`` and those who manage all volunteers
    also while it only asks for dietary requirements (Catering). ``by_role``: whether a role of
    theirs checks in, asked only when it matters."""
    if loc or Cap.TOURNAMENT_VOLUNTEERS_MANAGE in caps:
        return checkin or vouchers or dietary
    return (checkin or vouchers) and (Cap.VOLUNTEERS_MANAGE in caps or by_role())


def has_application_page(user, slug, is_referee) -> bool:
    """Whether ``/volunteer/`` shows ``user`` more than a closed notice: a referee, an applied
    person always, an approved one while the tournament is not archived, a declined
    one only while requests are open."""
    if is_referee:
        return True
    person = (
        Person.objects.filter(tournament__slug=slug, user=user).select_related("tournament").first()
    )
    if person is None:
        return False
    tournament = person.tournament
    if person.status == Person.Status.APPROVED:
        return not tournament.is_archived
    return person.status in UNDECIDED or tournament.accepts_volunteer_requests


def _tournament_context(user, slug, is_region_admin, request, match):
    """Signed-in tournament context, plus the page's league and sidebar section (both reused
    by the breadcrumb trail)."""
    # One query for the caller's membership, how volunteers apply and how they are approved, who
    # sends the visa letters and whether one is stored, and whether anything is on site.
    row = (
        Tournament.objects.filter(slug=slug)
        .annotate(
            membership_role=Subquery(
                TournamentMembership.objects.filter(user=user, tournament=OuterRef("pk")).values(
                    "role"
                )[:1]
            ),
            letters_left=Exists(VisaLetter.objects.filter(tournament=OuterRef("pk"))),
        )
        .values_list(
            "pk",
            "membership_role",
            "people_source",
            "approval_mode",
            "accommodation_enabled",
            "visa_letters_offered",
            "visa_letters_by",
            "letters_left",
            "checkin_enabled",
            "vouchers_enabled",
            "asks_dietary",
        )
        .first()
    )
    if row is None:
        return {}, None, None
    (
        tournament_id,
        membership_role,
        people_source,
        approval_mode,
        accommodation,
        letters_offered,
        letters_by,
        letters_left,
        *on_site,
    ) = row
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
        request=request,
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
    saved = preferences(request, slug)
    filtered_lists = {key for key, value in saved.items() if value and key != PINS}
    is_referee = is_linked_referee(user, slug)
    if snapshot.everything:
        # A host's snapshot skips reviewer rows, but a host may hold one.
        from documents.models import Reviewer

        is_reviewer = Reviewer.objects.filter(user=user, league__tournament__slug=slug).exists()
    else:
        is_reviewer = bool(snapshot.reviewed)
    # The badge counts what Volunteer applications lists.
    application_count = (
        decidable_count(user, slug, snapshot) if Cap.STAFF_GRANT in snapshot.caps() else 0
    )
    slot_manager = people_source == Tournament.PeopleSource.SLOT_MANAGER
    international = approval_mode == ApprovalMode.INTERNATIONAL
    regions = loc_regions(user, tournament_id) if international else None
    loc = regions is not None
    if loc and not application_count:
        application_count = decidable_count(user, slug, snapshot)
    letters_to_send = None
    if Cap.TOURNAMENT_VOLUNTEERS_MANAGE in snapshot.caps():
        # Only an international event has Cvent to send them.
        if letters_offered and not (international and letters_by == VisaLettersBy.CVENT):
            letters_to_send = to_send_count(slug)
        elif letters_left:
            letters_to_send = 0  # letters from when the organizers sent them, to remove
    ctx = {
        "nav_tournament_leagues": leagues,
        "nav_has_soccer": any(league.league_type == League.Type.SOCCER for league in leagues),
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
        "nav_people": people_links(
            snapshot,
            slug,
            getattr(match, "view_name", None),
            application_count,
            slot_manager=slot_manager,
            applications_open=slot_manager
            and Cap.STAFF_GRANT in snapshot.caps()
            and bool(application_count or decidable_count(user, slug, snapshot, OPEN)),
            international=international,
            loc=loc,
            loc_places=bool(regions),
            accommodation=bool(accommodation),
            visa_letters=letters_to_send,
        ),
        "nav_application_count": application_count,
        "nav_check_in": opens_check_in(
            snapshot.caps(), loc, *on_site, by_role=lambda: checks_in(user, tournament_id)
        ),
        "nav_is_loc": loc,
        "nav_email_volunteers": loc
        or bool(committee_sports(snapshot))
        or is_exec(snapshot)
        or emails_by_role(user, tournament_id),
        # Sport-wide: a committee member has the results desk before the first soccer league
        # exists.
        "nav_soccer_caps": snapshot.caps(sport=League.Type.SOCCER),
        "nav_jump_runs": (
            JUDGE in snapshot.grants or Cap.RESULTS_ENTER in snapshot.caps(sport=League.Type.RESCUE)
        )
        and any(league.league_type == League.Type.RESCUE for league in leagues),
        "nav_my_matches_url": (
            reverse("tournament:my_matches", kwargs={"slug": slug}) if is_referee else None
        ),
        "nav_my_reviews_url": (
            reverse("documents:my_reviews", kwargs={"slug": slug}) if is_reviewer else None
        ),
        "nav_my_inspections_url": my_inspections_url(snapshot, slug),
        "nav_my_interviews_url": my_interviews_url(snapshot, slug),
        # Whoever has an application page here: applied or approved (and so its retraction), or
        # declined while new requests are open.
        "nav_my_application_url": (
            reverse("tournament:volunteer_form", kwargs={"slug": slug})
            if has_application_page(user, slug, is_referee)
            else None
        ),
        "nav_filtered_lists": filtered_lists,
        "nav_pins": saved.get(PINS, []),
        "nav_draft_count": draft_count(user, slug, snapshot),
        "nav_enquiry_count": waiting_count(slug, snapshot),
    }
    ctx["nav_quick_results"] = Cap.RESULTS_ENTER in ctx["nav_soccer_caps"] and (
        ctx["nav_low_role"] or ctx["nav_has_soccer"]
    )
    ctx["nav_in_sport_tree"] = any(group.current for group in ctx["nav_sports"])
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
        ctx.update(_account_context(user, is_region_admin, request))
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
        ctx["nav_jump_target"] = jump_target(
            matches=Cap.RESULTS_ENTER in ctx["nav_soccer_caps"], runs=ctx["nav_jump_runs"]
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
