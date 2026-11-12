"""Rescue self-service access through private links or registered contact accounts.

Account mode keeps the reserved ``account`` URL marker through every surface.
It never returns a team's reusable private token to a contact's account.
"""

import secrets

from auditlog.models import LogEntry
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import View

from core.archive import lock_tournament
from core.audit import REDACTED, audit_context, log_change
from core.mixins import CapabilityRequiredMixin, archive_lock, refusing_late_archive
from core.models import League, Team, Tournament
from core.roles import Cap, Sport
from core.scopes import can
from core.team_contacts import linked_teams
from rescue.models import RescueTeamProfile


class TeamServicesRequiredMixin(CapabilityRequiredMixin):
    """Staff pages for cabinet, reservations and surveys: hosts and the rescue committee.

    ``Cap.RESCUE_TEAM_SERVICES`` is checked anywhere in the rescue sport; pages that
    show or change one league's data narrow it with ``can_use_league``.
    """

    required_caps = Cap.RESCUE_TEAM_SERVICES
    capability_sport = Sport.RESCUE

    def can_use_league(self, league):
        return Cap.RESCUE_TEAM_SERVICES in self.staff.caps(league)


class TeamResourcesRequiredMixin(CapabilityRequiredMixin):
    """Staff pages for the Cabinet and surveys (#402): hosts and the committee of any sport.

    ``Cap.TEAM_RESOURCES`` is checked anywhere in the tournament; pages that show or change
    one league's data narrow it with ``can_use_league``, so a committee only reaches the
    leagues of its own sport. Rescue's committee holds it as before."""

    required_caps = Cap.TEAM_RESOURCES
    capability_sport = None

    def can_use_league(self, league):
        return Cap.TEAM_RESOURCES in self.staff.caps(league)


def get_or_create_team_profile(team):
    """Lazily create a RescueTeamProfile the first time a self-service
    feature needs one for ``team``. Teams created through the normal Team
    CRUD/CSV import don't need a profile until a host enables document
    submission, a survey targets them, a cabinet folder is uploaded to,
    etc."""
    profile, _created = RescueTeamProfile.objects.get_or_create(team=team)
    return profile


def portal_home_path(team, token):
    """The portal home of ``team``: the neutral ``materials:`` path for every sport but Rescue,
    whose own ``rescue/team/...`` links keep working."""
    name = (
        "rescue:team_portal_home"
        if team.league.league_type == League.Type.RESCUE
        else "materials:team_portal_home"
    )
    return reverse(
        name, kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk, "token": token}
    )


def team_portal_url(request, team):
    """Absolute portal-home URL for ``team``. Creates the profile on first use, so only
    call it from a write (a POST); GET pages read tokens themselves."""
    profile = get_or_create_team_profile(team)
    return request.build_absolute_uri(portal_home_path(team, profile.access_token))


class TeamPortalMixin:
    """Resolve the tournament, team and access mode for every portal request.

    Private links work without login or public tournament visibility. Account
    requests require a current contact address or the existing staff capability.
    Neither path gives contacts staff rights or deadline overrides.
    """

    def dispatch(self, request, *args, **kwargs):
        self.tournament = get_object_or_404(Tournament, slug=kwargs["slug"])
        self.team = get_object_or_404(
            Team, pk=kwargs["team_pk"], league__tournament=self.tournament
        )
        self.portal_token = kwargs["token"]
        if self.portal_token == "account":
            if not request.user.is_authenticated or not request.user.is_active:
                raise Http404
            # The address is checked afresh for each read, upload and download.
            contact_access = linked_teams(request.user).filter(pk=self.team.pk).exists()
            # Every team has a portal. Staff of the team's sport: Rescue team services, or the
            # documents capability (soccer materials).
            staff_access = any(
                can(request.user, self.tournament, cap, league=self.team.league)
                for cap in (Cap.RESCUE_TEAM_SERVICES, Cap.TEAM_RESOURCES, Cap.DOCS_CONFIGURE)
            )
            if not (contact_access or staff_access):
                raise Http404
            self.profile = self._account_profile()
        else:
            try:
                self.profile = RescueTeamProfile.objects.get(
                    team=self.team, access_token=self.portal_token
                )
            except RescueTeamProfile.DoesNotExist:
                raise Http404 from None
        # The credential (private link or account) is the role check here, so the archive
        # lock comes right after it, for both.
        home = portal_home_path(self.team, self.portal_token)
        if locked := archive_lock(self, request, self.tournament, back_url=home):
            return locked
        # Every write of a portal request names the team's portal; the actor stays the
        # signed-in contact in account mode, and is nobody on a private link.
        with audit_context(
            additional_data={
                "source": "portal",
                "via_portal": {"team": self.team.pk, "name": self.team.name},
            }
        ):
            # An archive that lands after the check above is refused on the locked row (423).
            return refusing_late_archive(request, super().dispatch, *args, **kwargs)

    #: A view that renders without touching the profile sets this, so a first visit
    #: through an account does not write on a GET (see ``TeamPortalHomeView``).
    read_only_profile = False

    def _account_profile(self):
        """The team's profile, created on first use while the tournament is live.

        Archived, nothing may be written, not even on a GET: a team that never had a
        portal has none to open (the same as a private link that was never made). A
        read-only view (the portal home) never creates one on a GET either.
        """
        profile = RescueTeamProfile.objects.filter(team=self.team).first()
        if profile is not None:
            return profile
        if self.tournament.is_archived:
            raise Http404
        if self.read_only_profile and self.request.method in ("GET", "HEAD"):
            return RescueTeamProfile(team=self.team)  # unsaved placeholder
        return get_or_create_team_profile(self.team)

    def staff_can(self, cap):
        """Whether the signed-in caller holds ``cap`` in the team's league. Such staff
        revisiting a team's portal link bypass the deadline/enabled gates that apply
        to the team itself; everyone else stays token-gated."""
        return can(self.request.user, self.tournament, cap, league=self.team.league)


class TeamPortalHomeView(TeamPortalMixin, View):
    """Team-facing landing page: links to whichever self-service surfaces
    are actually available for this team (mirrors the source CMS's
    ``mypage.pug`` card grid). Each self-service slice (document/survey/
    cabinet) contributes its own conditional section -- see
    ``rescue/documents.py``, ``rescue/surveys.py``, ``rescue/cabinet.py``.
    """

    template_name = "rescue/portal_home.html"
    read_only_profile = True

    def get(self, request, *args, **kwargs):
        from core.ical.views import team_calendar
        from core.team_schedule import team_schedule

        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "team": self.team,
                "profile": self.profile,
                "portal_token": self.portal_token,
                "schedule": team_schedule(self.team, include_results=True),
                # The team's own calendar link (W-7): shown here, made from here.
                "calendar": team_calendar(request, self.team),
                "calendar_action_url": reverse(
                    "materials:team_portal_calendar",
                    kwargs={
                        "slug": self.tournament.slug,
                        "team_pk": self.team.pk,
                        "token": self.portal_token,
                    },
                ),
            },
        )


class TeamPortalCalendarView(TeamPortalMixin, View):
    """POST ``action`` = create / rotate / revoke the team's own calendar link, from its portal
    (the private link or the account is the credential, like the rest of the portal). Under the
    tournament lock, so an archived tournament refuses it."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        from core.archive import TournamentArchived
        from core.ical import links
        from core.mixins import archived_response

        with transaction.atomic():
            try:
                lock_tournament(self.tournament.pk)
            except TournamentArchived as exc:
                return archived_response(request, exc.tournament)
            message = links.apply_action(
                request.POST.get("action"), self.tournament, "team", team=self.team
            )
        if message is None:
            messages.error(request, "Choose what to do with the calendar link.")
        else:
            messages.success(request, message)
        return redirect(portal_home_path(self.team, self.portal_token))


class TeamPortalCreateView(TeamServicesRequiredMixin, View):
    """POST for hosts and the rescue committee that makes a team's portal profile (and
    private link) on demand. The committee is limited to the leagues it holds team
    services in.

    Pages that list teams only read, so this is the one place a link gets minted for a
    team that has none. The archive lock answers 423 for an archived tournament.
    """

    http_method_names = ["post", "options"]
    league_type = League.Type.RESCUE

    def post(self, request, *args, **kwargs):
        team = get_object_or_404(
            Team,
            pk=self.kwargs["team_pk"],
            league__tournament=self.tournament,
            league__league_type=self.league_type,
        )
        if not self.can_use_league(team.league):
            raise PermissionDenied(
                f"You do not manage team portals for {team.league.name} in {self.tournament.name}."
            )
        _profile, created = RescueTeamProfile.objects.get_or_create(team=team)
        if created:
            messages.success(request, f"Portal link created for {team.name}.")
        else:
            messages.info(request, f"{team.name} already has a portal link.")
        back = request.META.get("HTTP_REFERER", "")
        if back and url_has_allowed_host_and_scheme(
            back, allowed_hosts={request.get_host()}, require_https=request.is_secure()
        ):
            return redirect(back)
        return redirect(
            "tournament:team_edit", slug=self.tournament.slug, abbrev=team.league.abbrev, pk=team.pk
        )


class SoccerTeamPortalCreateView(TeamPortalCreateView):
    """The same for soccer teams: hosts and anyone who sets up the materials."""

    required_caps = Cap.DOCS_CONFIGURE
    capability_sport = Sport.SOCCER
    league_type = League.Type.SOCCER

    def can_use_league(self, league):
        return Cap.DOCS_CONFIGURE in self.staff.caps(league)


class TeamPortalRegenerateView(CapabilityRequiredMixin, View):
    """Only hosts can revoke private links. Rotation leaves account access intact."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    def _team(self):
        return get_object_or_404(
            Team,
            pk=self.kwargs["team_pk"],
            league__tournament=self.tournament,
        )

    def get(self, request, *args, **kwargs):
        return render(
            request,
            "rescue/portal_regenerate.html",
            {
                "tournament": self.tournament,
                "team": self._team(),
            },
        )

    def post(self, request, *args, **kwargs):
        team = self._team()
        with transaction.atomic():
            lock_tournament(self.tournament.pk)  # re-checks the archive (#213)
            profile = get_or_create_team_profile(team)
            profile = RescueTeamProfile.objects.select_for_update().get(pk=profile.pk)
            profile.access_token = secrets.token_urlsafe(32)
            profile.save(update_fields=["access_token"])
            log_change(
                profile,
                action=LogEntry.Action.UPDATE,
                actor=request.user,
                changes={"access_token": [REDACTED, REDACTED]},
            )
        messages.success(request, "Private link regenerated. Previous links no longer work.")
        return redirect(
            "tournament:team_edit", slug=self.tournament.slug, abbrev=team.league.abbrev, pk=team.pk
        )
