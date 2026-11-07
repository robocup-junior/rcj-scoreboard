"""Team self-service access to the team portal, through private links or registered contact
accounts.

Account mode keeps the reserved ``account`` URL marker through every surface.
It never returns a team's reusable private token to a contact's account.
"""

import secrets

from django.contrib import messages
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import View

from core.archive import lock_tournament
from core.audit import audit_context
from core.mixins import CapabilityRequiredMixin, archive_lock, refusing_late_archive
from core.models import Team, Tournament
from core.roles import Cap
from core.scopes import can
from core.team_contacts import linked_teams
from documents.models import TeamPortal


class TeamResourcesRequiredMixin(CapabilityRequiredMixin):
    """Staff pages for the Cabinet and surveys (#402): hosts and the committee of any sport.

    ``Cap.TEAM_RESOURCES`` is checked anywhere in the tournament; pages that show or change
    one league's data narrow it with ``can_use_league``, so a committee only reaches the
    leagues of its own sport. Rescue's committee holds it as before."""

    required_caps = Cap.TEAM_RESOURCES
    capability_sport = None

    def can_use_league(self, league):
        return Cap.TEAM_RESOURCES in self.staff.caps(league)


_VIEW_AS_TEAM_CAPS = (Cap.TEAM_RESOURCES, Cap.DOCS_CONFIGURE)


def can_view_as_team(user, tournament, league):
    """Who may open a team's portal as the team: hosts and superusers, and anyone holding team
    resources or document setup in the team's league. Reviewers alone may not."""
    return any(can(user, tournament, cap, league=league) for cap in _VIEW_AS_TEAM_CAPS)


def ensure_portal(team):
    """The team's portal, made if missing; ``None`` for an archived tournament (nothing may
    be written there). Teams get one on creation, so a miss only means an old row."""
    portal = TeamPortal.objects.filter(team=team).first()
    if portal is None and not team.league.tournament.is_archived:
        portal, _created = TeamPortal.objects.get_or_create(team=team)
    return portal


def ensure_portals(tournament):
    """A portal for every team of ``tournament`` (a no-op while it is archived). Run on
    unarchive, for teams that were made or left without one while it was archived."""
    for team in Team.objects.filter(league__tournament=tournament).select_related(
        "league__tournament"
    ):
        ensure_portal(team)


@receiver(post_save, sender=Team, dispatch_uid="documents.portal.on_team_create")
def _portal_on_team_create(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        ensure_portal(instance)


def portal_home_path(team, token):
    """The portal home of ``team``."""
    return reverse(
        "portal:home",
        kwargs={"slug": team.league.tournament.slug, "team_pk": team.pk, "token": token},
    )


def team_portal_url(request, team):
    """Absolute portal-home URL for ``team``."""
    profile = team.portal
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
            # Every team has a portal. Staff may open it as the team (View as team): hosts,
            # superusers and whoever holds team resources or document setup in its league.
            staff_access = can_view_as_team(request.user, self.tournament, self.team.league)
            if not (contact_access or staff_access):
                raise Http404
            self.profile = self._account_profile()
            self.viewing_as_staff = staff_access and not contact_access
        else:
            self.viewing_as_staff = False
            try:
                self.profile = TeamPortal.objects.get(
                    team=self.team, access_token=self.portal_token
                )
            except TeamPortal.DoesNotExist:
                raise Http404 from None
        # The credential (private link or account) is the role check here, so the archive
        # lock comes right after it, for both.
        home = portal_home_path(self.team, self.portal_token)
        if locked := archive_lock(self, request, self.tournament, back_url=home):
            return locked
        # Every write of a portal request names the team's portal; the actor stays the
        # signed-in contact in account mode, and is nobody on a private link. Staff acting
        # as the team are recorded as themselves, with the team named.
        audit_data = {
            "source": "portal",
            "via_portal": {"team": self.team.pk, "name": self.team.name},
        }
        self.view_as_team = request.view_as_team = None
        if self.viewing_as_staff:
            audit_data |= {"team": self.team.pk, "as_team": True}
            self.view_as_team = request.view_as_team = {
                "team": self.team,
                "back_url": self._back_url(),
                "closed_since": None,
            }
        with audit_context(additional_data=audit_data):
            # An archive that lands after the check above is refused on the locked row (423).
            return refusing_late_archive(request, super().dispatch, *args, **kwargs)

    #: A view that renders without touching the profile sets this, so a first visit
    #: through an account does not write on a GET (see ``TeamPortalHomeView``).
    read_only_profile = False

    def _back_url(self):
        """Where the View as team banner leads back to: the staff page the link came from
        (``?back=``, kept in the session for the portal pages after it), else the team page."""
        key = f"view_as_back_{self.team.pk}"
        back = self.request.GET.get("back", "")
        if url_has_allowed_host_and_scheme(
            back, allowed_hosts={self.request.get_host()}, require_https=self.request.is_secure()
        ):
            self.request.session[key] = back
        return self.request.session.get(key) or reverse(
            "tournament:team_edit",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.team.league.abbrev,
                "pk": self.team.pk,
            },
        )

    def note_closed_for_teams(self, since):
        """The page's gate is shut for teams since ``since``: the View as team banner says so."""
        if self.view_as_team is not None:
            self.view_as_team["closed_since"] = since

    def _account_profile(self):
        """The team's profile, created on first use while the tournament is live.

        Archived, nothing may be written, not even on a GET: a team that never had a
        portal has none to open (the same as a private link that was never made). A
        read-only view (the portal home) never creates one on a GET either.
        """
        profile = TeamPortal.objects.filter(team=self.team).first()
        if profile is not None:
            return profile
        if self.tournament.is_archived:
            raise Http404
        if self.read_only_profile and self.request.method in ("GET", "HEAD"):
            return TeamPortal(team=self.team)  # unsaved placeholder
        return ensure_portal(self.team)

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
    ``documents/submit.py``, ``documents/surveys.py``, ``documents/cabinet.py``.
    """

    template_name = "portal/home.html"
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
                    "portal:calendar",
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
            "portal/regenerate.html",
            {
                "tournament": self.tournament,
                "team": self._team(),
            },
        )

    def post(self, request, *args, **kwargs):
        team = self._team()
        with transaction.atomic():
            lock_tournament(self.tournament.pk)  # re-checks the archive (#213)
            profile = TeamPortal.objects.select_for_update().get(team=team)
            profile.access_token = secrets.token_urlsafe(32)
            profile.save(update_fields=["access_token"])
        messages.success(request, "Private link regenerated. Previous links no longer work.")
        return redirect(
            "tournament:team_edit", slug=self.tournament.slug, abbrev=team.league.abbrev, pk=team.pk
        )
