"""Team self-service portal: a single bearer token gates every team-facing
Rescue self-service surface (document submission, survey answers, cabinet
read view). Mirrors the source CMS's ``Team.document.token``, which is
*not* document-specific despite its name -- see the CMS migration plan's
"Phase 4/5: Self-Service Operations" section, cross-cutting decision.
"""

from django.http import Http404
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.views.generic import View

from core.mixins import CapabilityRequiredMixin, archive_lock
from core.models import Team, Tournament
from core.roles import Cap, Sport
from core.scopes import can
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


def get_or_create_team_profile(team):
    """Lazily create a RescueTeamProfile the first time a self-service
    feature needs one for ``team``. Teams created through the normal Team
    CRUD/CSV import don't need a profile until a host enables document
    submission, a survey targets them, a cabinet folder is uploaded to,
    etc."""
    profile, _created = RescueTeamProfile.objects.get_or_create(team=team)
    return profile


def team_portal_url(request, team):
    """Absolute portal-home URL for ``team``, for host-facing "copy link"
    buttons. Creates the profile on first use."""
    profile = get_or_create_team_profile(team)
    path = reverse(
        "rescue:team_portal_home",
        kwargs={
            "slug": team.league.tournament.slug,
            "team_pk": team.pk,
            "token": profile.access_token,
        },
    )
    return request.build_absolute_uri(path)


class TeamPortalMixin:
    """Resolve ``self.tournament`` / ``self.team`` / ``self.profile`` from
    the portal URL (``team_pk`` + ``token``). The token IS the entire
    security boundary -- deliberately does NOT chain through
    ``PublicOrMemberMixin``: a team with a valid portal link must reach it
    regardless of whether the tournament itself is public or private,
    exactly like the source CMS's team-facing document/survey/cabinet
    routes, which never check competition visibility, only the team token.
    """

    def dispatch(self, request, *args, **kwargs):
        self.tournament = get_object_or_404(Tournament, slug=kwargs["slug"])
        self.team = get_object_or_404(
            Team, pk=kwargs["team_pk"], league__tournament=self.tournament
        )
        try:
            self.profile = RescueTeamProfile.objects.get(
                team=self.team, access_token=kwargs["token"]
            )
        except RescueTeamProfile.DoesNotExist:
            raise Http404 from None
        # The token is the role check here, so the archive lock comes right after it.
        home = reverse(
            "rescue:team_portal_home",
            kwargs={
                "slug": self.tournament.slug,
                "team_pk": self.team.pk,
                "token": kwargs["token"],
            },
        )
        if locked := archive_lock(self, request, self.tournament, back_url=home):
            return locked
        return super().dispatch(request, *args, **kwargs)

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

    def get(self, request, *args, **kwargs):
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "team": self.team,
                "profile": self.profile,
            },
        )
