"""The app shell around every page: the sidebar, the topbar trail and the results desk."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import NamedTuple
from urllib.parse import urlencode

from django.conf import settings
from django.db.models import Count, OuterRef, Subquery
from django.urls import reverse

from core.enquiries.access import waiting_count
from core.mail.models import Mailing
from core.models import League, RegionAdmin, Team, Tournament, TournamentMembership
from core.people.applications import awaiting_count
from core.people.approval_models import ApprovalGroup, ApprovalMode
from core.people.approvers import group_sides
from core.people.models import Person
from core.people.registration import international_seats
from core.people.role_edit import opens_roles_page
from core.people.role_tokens import role_names
from core.people.seats import JUDGE
from core.roles import Cap
from core.scopes import (
    has_link_beyond_roles,
    is_below_committee,
    is_linked_referee,
    shell_snapshot,
    tournaments_visible_to,
    user_is_committee_anywhere,
)
from core.sports import STAGES_PREFETCH, NavSport, page_sport, sport_tree
from core.web import crumbs
from core.web.nav import jump_target
from core.web.nav_sections import SHARED_NAMESPACES, SHARED_VIEWS, resolve_section
from core.web.saved_filters import PINS, preferences
from documents.models import Reviewer
from inspection.nav import sports_holding

# URL namespaces mounted under /t/<slug>/ whose `slug` kwarg names a tournament.
_TOURNAMENT_SCOPED_NAMESPACES = frozenset(
    {"tournament", "soccer", "rescue", "onstage", *SHARED_NAMESPACES, "portal"}
)


def scoped_slug(request) -> str | None:
    match = getattr(request, "resolver_match", None)
    if match is not None and match.namespace in _TOURNAMENT_SCOPED_NAMESPACES:
        return match.kwargs.get("slug")
    return None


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


def own_work_sports(snapshot, does: Cap, configures: Cap) -> list[str]:
    """The sports where the caller does the work (inspects, interviews) but does not set it up:
    who gets the sidebar's "My ..." link. The committee and hosts reach the work through the
    sport's tool."""
    if snapshot.everything:
        return []
    configuring = sports_holding(snapshot, (configures,))
    return [s for s in sports_holding(snapshot, (does,)) if s not in configuring]


def _draft_count(user, slug, snapshot) -> int:
    """Drafts in the sidebar's Mail group: hosts count every draft of the tournament, a
    committee its own; 0 for anyone who may not send mail."""
    if Cap.MAIL_SEND not in snapshot.caps():
        return 0
    drafts = Mailing.objects.filter(tournament__slug=slug, status=Mailing.Status.DRAFT)
    return drafts.count() if snapshot.everything else drafts.filter(created_by=user).count()


def _has_application_page(user, slug, is_referee) -> bool:
    """Whether ``/volunteer/`` shows ``user`` more than a closed notice: a referee, an applied
    person always, an approved one while the tournament is public and not archived, a declined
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
        return tournament.is_public and not tournament.is_archived
    waiting = person.status in (Person.Status.APPLIED, Person.Status.HELD)
    return waiting or tournament.accepts_volunteer_requests


@dataclass(frozen=True)
class _PeopleFacts:
    """What decides the People entries: the caller's rights and the tournament's settings."""

    caps: frozenset[Cap]
    opens_roles: bool
    waiting: int  # applications that wait for the caller's decision
    slot_manager: bool  # volunteers apply in the slot manager, not here
    on_site: bool  # the tournament checks in, hands out vouchers or asks for dietary needs
    works_cases: bool  # on the international side of an international tournament
    confirms_beds: bool  # approves applicants of a tournament that offers beds


class _PeopleEntry(NamedTuple):
    label: str
    route: str  # in the tournament namespace, with the query that opens it
    pages: tuple[str, ...]  # the other pages it is active on, by the start of their names
    shown: Callable[[_PeopleFacts], bool]


_APPLICATION_PAGES = ("application", "past_event_")
# On site is a layout of the Everyone page.
_ON_SITE = "people?view=onsite"

# In order; the group links to the first one shown.
_PEOPLE: tuple[_PeopleEntry, ...] = (
    # A sport committee's too, scoped to its sport (core.views.people).
    _PeopleEntry(
        "Everyone",
        "people",
        ("person_", "people_import"),
        lambda p: Cap.VOLUNTEERS_MANAGE in p.caps,
    ),
    # In a slot manager tournament the list stays while applications still wait; after that the
    # entry leads organizers to its settings (past tournaments) and is gone for the rest.
    _PeopleEntry(
        "Volunteer applications",
        "applications",
        _APPLICATION_PAGES,
        lambda p: Cap.STAFF_GRANT in p.caps and (not p.slot_manager or p.waiting > 0),
    ),
    _PeopleEntry(
        "Volunteer applications",
        "applications_settings",
        _APPLICATION_PAGES,
        lambda p: p.slot_manager and not p.waiting and Cap.TOURNAMENT_VOLUNTEERS_MANAGE in p.caps,
    ),
    # A slot manager tournament serves no join links: the page is only a notice there.
    _PeopleEntry(
        "Join links",
        "join_links",
        ("join_link_", "join_warning_done"),
        lambda p: Cap.TOURNAMENT_SETTINGS in p.caps and not p.slot_manager,
    ),
    _PeopleEntry("Roles", "roles", ("role", "qualification"), lambda p: p.opens_roles),
    _PeopleEntry(
        "Accommodation",
        "accommodation",
        ("accommodation_",),
        lambda p: p.confirms_beds or Cap.TOURNAMENT_VOLUNTEERS_MANAGE in p.caps,
    ),
    _PeopleEntry(
        "On site",
        _ON_SITE,
        ("onsite",),
        lambda p: p.on_site and Cap.TOURNAMENT_VOLUNTEERS_MANAGE in p.caps,
    ),
    # The international side's, not the organizers' (core.people.registration.works_cases).
    _PeopleEntry("Cvent registration", "registration", ("registration_",), lambda p: p.works_cases),
)


def _people_links(facts: _PeopleFacts, slug: str, request, view_name: str) -> list[dict]:
    """The People entries the caller may open, each with its url, active flag and badge."""
    entries = [entry for entry in _PEOPLE if entry.shown(facts)]
    page = view_name.removeprefix("tournament:")
    # On a sport's page Everyone shows its table for ?view=onsite (core.views.onsite).
    if (
        page == "people"
        and request.GET.get("view") == "onsite"
        and request.GET.get("sport") not in League.Type.values
        and any(entry.route == _ON_SITE for entry in entries)
    ):
        page = _ON_SITE
    links = []
    for entry in entries:
        name, mark, query = entry.route.partition("?")
        links.append(
            {
                "label": entry.label,
                "url": reverse(f"tournament:{name}", kwargs={"slug": slug}) + mark + query,
                "active": page == entry.route or page.startswith(entry.pages),
                "badge": facts.waiting if name == "applications" else 0,
            }
        )
    return links


@dataclass
class Shell:
    """What ``base.html`` and ``_sidebar.html`` read, by the names they read it under. The
    defaults are the shell of a signed-out visitor outside a tournament."""

    current_tournament_slug: str | None = None
    # The "Test mode: nothing is delivered" strip, for every signed-in user.
    mail_test_mode: bool = False
    nav_tournaments: list[Tournament] = field(default_factory=list)
    can_create_tournament: bool = False
    display_name: str | None = None
    role_label: str | None = None
    # Home without the sidebar, for people below the committee everywhere.
    nav_hide_sidebar: bool = False

    nav_tournament_leagues: list[League] = field(default_factory=list)
    nav_tournament_team_count: int = 0
    nav_has_soccer: bool = False
    # The Leagues tree, one group per sport the tournament has, and whether the current page
    # sits in one of its branches, which marks it there.
    nav_sports: list[NavSport] = field(default_factory=list)
    nav_in_sport_tree: bool = False

    # The caller's capabilities anywhere here: ``"mail.send" in nav_caps``.
    nav_caps: frozenset[Cap] = frozenset()
    # Sport-wide: a committee member has the results desk before the first soccer league exists.
    nav_soccer_caps: frozenset[Cap] = frozenset()
    nav_is_host: bool = False
    # A staff seat here (admin, host, a role grant or a reviewer row): only they see the admin
    # sidebar. Applicants, team contacts and the public see their own pages only.
    nav_is_staff: bool = False
    # Below the committee here: the sidebar shows the Dashboard and the own-role entries only.
    nav_low_role: bool = False

    nav_people: list[dict] = field(default_factory=list)
    # Volunteer applications that wait for the caller's decision.
    nav_application_count: int = 0
    nav_draft_count: int = 0
    # Enquiries the caller sees that wait for an answer (core.enquiries.access).
    nav_enquiry_count: int = 0
    nav_my_matches_url: str | None = None
    nav_my_reviews_url: str | None = None
    nav_my_inspections_url: str | None = None
    nav_my_interviews_url: str | None = None
    nav_my_application_url: str | None = None
    # The lists with a saved filter get a dot; the pinned entries are saved next to them.
    nav_filtered_lists: frozenset[str] = frozenset()
    nav_pins: list[str] = field(default_factory=list)

    # Which sidebar section the current page belongs to (core.web.nav_sections).
    nav_section_key: str | None = None
    # The topbar trail after the tournament.
    nav_crumbs: list[crumbs.Crumb] = field(default_factory=list)
    nav_quick_results: bool = False
    # The soccer results desk in the topbar: never on a rescue page.
    nav_show_results_desk: bool = False
    nav_jump_runs: bool = False
    nav_jump_target: str = ""

    @classmethod
    def of(cls, request) -> Shell:
        """The shell of ``request``; the tournament is only queried on /t/<slug>/ pages."""
        user = getattr(request, "user", None)
        match = getattr(request, "resolver_match", None)
        view_name = getattr(match, "view_name", None) or ""
        slug = scoped_slug(request)
        shell = cls(current_tournament_slug=slug)
        # The team portal has its own shell: it renders none of the staff sidebar or trail.
        in_tournament = slug is not None and match.namespace != "portal"
        signed_in = user is not None and user.is_authenticated
        is_region_admin = signed_in and RegionAdmin.objects.filter(user=user).exists()
        if signed_in:
            shell._add_account(request, is_region_admin)
            shell.nav_hide_sidebar = view_name == "core:home" and not user_is_committee_anywhere(
                user
            )
        if in_tournament and signed_in:
            shell._load_leagues()
        league = None
        if in_tournament:
            league = crumbs.find_league(match, shell.nav_tournament_leagues if signed_in else None)
        sport = _shared_page_sport(request, match, league)
        section = resolve_section(view_name, sport)
        shell.nav_section_key = section.key if section else None
        if not in_tournament:
            return shell
        if signed_in:
            shell._add_tournament(request, view_name, league, sport, is_region_admin)
        shell.nav_crumbs = crumbs.trail(
            match, section, request.path, league, user, staff=shell.nav_is_staff
        )
        enters_results = Cap.RESULTS_ENTER in shell.nav_soccer_caps
        shell.nav_show_results_desk = (
            enters_results and page_sport(league, shell.nav_section_key) != League.Type.RESCUE
        )
        shell.nav_jump_target = jump_target(matches=enters_results, runs=shell.nav_jump_runs)
        return shell

    def _add_account(self, request, is_region_admin: bool) -> None:
        user = request.user
        self.mail_test_mode = bool(settings.MAIL_TEST_MODE)
        self.nav_tournaments = list(
            tournaments_visible_to(user, request).order_by("-start_date", "name", "id")[:10]
        )
        self.can_create_tournament = user.is_superuser or is_region_admin
        self.display_name = user.get_full_name() or user.email
        if self.can_create_tournament:
            self.role_label = "site admin" if user.is_superuser else "region admin"

    def _load_leagues(self) -> None:
        self.nav_tournament_leagues = list(
            League.objects.filter(tournament__slug=self.current_tournament_slug)
            .order_by("order", "name")
            .select_related("inspection_setup")
            .annotate(nav_team_count=Count("teams"))
            .prefetch_related(STAGES_PREFETCH)
        )

    def _add_tournament(self, request, view_name, league, sport, is_region_admin) -> None:
        """What the signed-in caller sees of the tournament. ``league`` and ``sport`` are the
        page's."""
        user, slug = request.user, self.current_tournament_slug
        # One query for the caller's membership and the settings that decide the People entries;
        # empty for an unknown slug.
        row = (
            Tournament.objects.filter(slug=slug)
            .annotate(
                membership_role=Subquery(
                    TournamentMembership.objects.filter(
                        user=user, tournament=OuterRef("pk")
                    ).values("role")[:1]
                )
            )
            .values(
                "pk",
                "region",
                "membership_role",
                "people_source",
                "approval_mode",
                "accommodation_enabled",
                "checkin_enabled",
                "vouchers_enabled",
                "asks_dietary",
            )
            .first()
        ) or {}
        membership_role = row.get("membership_role")
        # Only a region admin costs a query for the site or region admin test of
        # ``core.scopes.staff_snapshot``.
        snapshot = shell_snapshot(
            user,
            slug=slug,
            is_admin=user.is_superuser
            or (
                is_region_admin
                and RegionAdmin.objects.filter(user=user, region=row.get("region")).exists()
            ),
            membership_role=membership_role,
        )
        self.nav_caps = snapshot.caps()
        self.nav_soccer_caps = snapshot.caps(sport=League.Type.SOCCER)
        self.nav_is_host = snapshot.everything
        self.nav_is_staff = snapshot.has_role
        self.nav_low_role = is_below_committee(snapshot)
        self._add_leagues(request, view_name, league, sport, snapshot)
        self._add_people(request, view_name, snapshot, row)
        self.nav_draft_count = _draft_count(user, slug, snapshot)
        self.nav_enquiry_count = waiting_count(slug, snapshot)

        # Rows are deleted when emptied, but check the value so a stray empty row never badges.
        saved = preferences(request, slug)
        self.nav_filtered_lists = frozenset(k for k, value in saved.items() if value and k != PINS)
        self.nav_pins = saved.get(PINS, [])

        is_referee = is_linked_referee(user, slug)
        self._add_own_work(user, snapshot, is_referee)
        if membership_role is not None:
            self.role_label = membership_role  # tournament role outranks site/region labels
        elif labels := snapshot.role_labels(
            # Each role by the name it has here (organizers may rename the built-in ones).
            role_names(slug) if snapshot.grants or snapshot.reviewed_sports else None
        ):
            # The referee banner says "referee", so the account chip names it next to a staff role.
            self.role_label = ", ".join(["Referee", *labels] if is_referee else labels)
        elif is_referee and not self.role_label:
            self.role_label = "Referee"

    def _add_leagues(self, request, view_name, league, sport, snapshot) -> None:
        """The Leagues tree, and the results links that depend on the sports played here."""
        user, leagues = request.user, self.nav_tournament_leagues
        # The public in a league (``PublicOrMemberMixin.public_in_league``); the link lookup runs
        # once, and only when some league is of a sport the caller holds no role in.
        no_role = [lg for lg in leagues if not snapshot.has_role_in_sport(lg.league_type)]
        is_public = bool(no_role) and not has_link_beyond_roles(user, leagues[0].tournament_id)
        for lg in leagues:
            lg.nav_caps = snapshot.caps(lg)
            lg.nav_public = is_public and lg in no_role
        self.nav_has_soccer = any(lg.league_type == League.Type.SOCCER for lg in leagues)
        # Each fetched league already carries this count; avoid another count query.
        self.nav_tournament_team_count = sum(lg.nav_team_count for lg in leagues)
        self.nav_sports = sport_tree(
            leagues,
            slug=self.current_tournament_slug,
            view_name=view_name,
            section_key=self.nav_section_key,
            current_league=league,
            stage_pk=request.resolver_match.kwargs.get("pk"),
            caps_for=lambda sport: snapshot.caps(sport=sport),
            order=user.nav_sport_order,
            sport_filter=sport,
        )
        self.nav_in_sport_tree = any(group.current for group in self.nav_sports)
        self.nav_quick_results = Cap.RESULTS_ENTER in self.nav_soccer_caps and (
            self.nav_low_role or self.nav_has_soccer
        )
        self.nav_jump_runs = (
            JUDGE in snapshot.grants or Cap.RESULTS_ENTER in snapshot.caps(sport=League.Type.RESCUE)
        ) and any(lg.league_type == League.Type.RESCUE for lg in leagues)

    def _add_people(self, request, view_name, snapshot, row) -> None:
        """The People entries; ``row`` holds the tournament's settings that decide them."""
        user, slug = request.user, self.current_tournament_slug
        # The badge counts what Volunteer applications lists.
        self.nav_application_count = (
            awaiting_count(user, slug, snapshot) if Cap.STAFF_GRANT in self.nav_caps else 0
        )
        # Junior execs (who open Roles) and the case workers of Cvent registration exist only in
        # an international tournament: one query there answers both, none elsewhere.
        seats = (
            international_seats(user, row["pk"])
            if row.get("approval_mode") == ApprovalMode.INTERNATIONAL
            else frozenset()
        )
        facts = _PeopleFacts(
            caps=self.nav_caps,
            opens_roles=opens_roles_page(snapshot) or ApprovalGroup.Kind.JUNIOR_EXECS in seats,
            waiting=self.nav_application_count,
            slot_manager=row.get("people_source") == Tournament.PeopleSource.SLOT_MANAGER,
            on_site=any(
                row.get(name) for name in ("checkin_enabled", "vouchers_enabled", "asks_dietary")
            ),
            works_cases=bool(seats),
            confirms_beds=bool(row.get("accommodation_enabled"))
            and bool(seats or group_sides(user, row["pk"])),
        )
        self.nav_people = _people_links(facts, slug, request, view_name)

    def _add_own_work(self, user, snapshot, is_referee: bool) -> None:
        """The links to the caller's own work, for whoever has some."""
        slug = self.current_tournament_slug

        def url(name: str, shown=True) -> str | None:
            return reverse(name, kwargs={"slug": slug}) if shown else None

        # A host's snapshot skips reviewer rows, but a host may hold one.
        is_reviewer = (
            Reviewer.objects.filter(user=user, league__tournament__slug=slug).exists()
            if snapshot.everything
            else bool(snapshot.reviewed)
        )
        self.nav_my_matches_url = url("tournament:my_matches", is_referee)
        self.nav_my_reviews_url = url("documents:my_reviews", is_reviewer)
        if inspects := own_work_sports(snapshot, Cap.INSPECTION_RECORD, Cap.LEAGUE_CONFIGURE):
            # Due today is on; one sport narrows the tab to it.
            query = {"due": 1, **({"sport": inspects[0]} if len(inspects) == 1 else {})}
            self.nav_my_inspections_url = f"{url('inspection:hub')}?{urlencode(query)}"
        self.nav_my_interviews_url = url(
            "interviews:my_interviews",
            own_work_sports(snapshot, Cap.INTERVIEW_SCORE, Cap.INTERVIEWS_CONFIGURE),
        )
        self.nav_my_application_url = url(
            "tournament:volunteer_form", _has_application_page(user, slug, is_referee)
        )


def nav(request) -> dict:
    """Context processor: the shell's fields by name."""
    return vars(Shell.of(request))
