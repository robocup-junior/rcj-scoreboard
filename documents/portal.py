"""The team portal: where a signed-in team contact (or staff, via View as team) opens a team's
documents, surveys, Cabinet files, schedule and calendar link.

There is no private link: ``/t/<slug>/team/<team_pk>/`` needs a visitor who is a registered
contact of that team (``core.team_contacts.linked_teams``), or staff who may view as team. An
anonymous visitor is sent to the contact sign-in and back; anyone else is told the team does not
exist.
"""

from urllib.parse import urlsplit

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import Resolver404, resolve, reverse
from django.views.generic import View

from core.archive import locks_tournament
from core.audit import audit_context
from core.mixins import archive_lock, refusing_late_archive
from core.models import Team, Tournament
from core.nav import safe_next_url
from core.roles import Cap
from core.scopes import can
from core.team_contacts import linked_teams

_VIEW_AS_TEAM_CAPS = (Cap.TEAM_RESOURCES, Cap.DOCS_CONFIGURE)


def portal_url(team, tournament=None) -> str:
    """The portal home of ``team``: a path from the site root, no token. A team contact opens it
    signed in; staff open it with View as team. ``tournament`` is the team's, when the caller
    has it (a list of teams then costs no query per team)."""
    tournament = tournament or team.league.tournament
    return reverse("portal:home", kwargs={"slug": tournament.slug, "team_pk": team.pk})


def can_view_as_team(user, team, tournament=None) -> bool:
    """Who may open ``team``'s portal as the team: hosts and site admins, and anyone holding team
    resources or document setup in the team's league. Reviewers alone may not."""
    tournament = tournament or team.league.tournament
    return any(can(user, tournament, cap, league=team.league) for cap in _VIEW_AS_TEAM_CAPS)


# What the View as team banner's back link is called, by the view it leads to.
_BACK_LABELS = (
    ("documents:teams", "Team access"),
    ("documents:", "Documents"),
    ("cabinet:", "Cabinet"),
    ("tournament:team_", "Teams"),
)
_BACK_FALLBACK = "the team list"


def back_label(url) -> str:
    """ "Teams", "Cabinet", "Team access" or "Documents" for the staff page ``url`` is, else "the
    team list"."""
    try:
        name = resolve(urlsplit(url).path).view_name
    except Resolver404:
        return _BACK_FALLBACK
    return next(
        (label for prefix, label in _BACK_LABELS if name.startswith(prefix)), _BACK_FALLBACK
    )


class TeamPortalMixin:
    """Resolve the tournament, team and who is looking, for every portal request.

    The visitor must be signed in. A registered contact of the team is the team. Staff who may
    view as team (``can_view_as_team``) see the same portal under a banner, may act in it, and
    are recorded as themselves with the team named; the deadline, per-team "enabled" and
    survey gates do not stop them. Both are checked afresh on every request; a contact has no
    staff rights, whatever they open.
    """

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            # Before any lookup: the answer must not tell whether the team or tournament exists.
            return redirect_to_login(request.get_full_path(), reverse("accounts:login"))
        self.tournament = get_object_or_404(Tournament, slug=kwargs["slug"])
        self.team = get_object_or_404(
            Team.objects.select_related("league__tournament"),
            pk=kwargs["team_pk"],
            league__tournament=self.tournament,
        )
        is_contact = linked_teams(user).filter(pk=self.team.pk).exists()
        self.viewing_as_staff = not is_contact and can_view_as_team(user, self.team)
        if not (is_contact or self.viewing_as_staff):
            raise Http404
        if locked := archive_lock(self, request, self.tournament, back_url=portal_url(self.team)):
            return locked
        # Every write of a portal request names the team's portal; the actor is the signed-in
        # user, and staff acting as the team say so.
        audit_data = {
            "source": "portal",
            "via_portal": {"team": self.team.pk, "name": self.team.name},
        }
        self.view_as_team = None
        if self.viewing_as_staff:
            audit_data |= {"team": self.team.pk, "as_team": True}
            back_url = self._back_url()
            self.view_as_team = {
                "team": self.team,
                "back_url": back_url,
                "back_label": back_label(back_url),
                "closed_since": None,
            }
        with audit_context(additional_data=audit_data):
            # An archive that lands after the check above is refused on the locked row (423).
            return refusing_late_archive(request, super().dispatch, *args, **kwargs)

    def _back_url(self):
        """Where the View as team banner leads back to: the staff page the link came from
        (``?next=``, kept in the session for the portal pages after it), else the team list."""
        key = f"view_as_back_{self.team.pk}"
        back = safe_next_url(self.request)
        if back:
            self.request.session[key] = back
        return self.request.session.get(key) or reverse(
            "tournament:team_list_all", kwargs={"slug": self.tournament.slug}
        )

    def note_closed_for_teams(self, since):
        """The page's gate is shut for teams since ``since``: the View as team banner says so."""
        if self.view_as_team is not None:
            self.view_as_team["closed_since"] = since

    def staff_can(self, cap):
        """Whether staff viewing as the team hold ``cap`` in its league: they bypass the deadline
        and "enabled" gates that apply to the team itself. A contact never does."""
        return self.viewing_as_staff and can(
            self.request.user, self.tournament, cap, league=self.team.league
        )

    def portal_context(self, **extra):
        """What every portal template shows: the tournament, the team, the banner's data."""
        return {
            "tournament": self.tournament,
            "team": self.team,
            "view_as_team": self.view_as_team,
            **extra,
        }


class TeamPortalHomeView(TeamPortalMixin, View):
    """The team's page: its schedule and calendar link, then the documents and surveys available
    to it ("Team tasks") and its Cabinet files."""

    template_name = "portal/home.html"

    def get(self, request, *args, **kwargs):
        from core.ical.views import is_host, team_calendar
        from core.team_schedule import team_schedule
        from documents.cabinet import team_cabinet_files

        return render(
            request,
            self.template_name,
            self.portal_context(
                schedule=team_schedule(self.team, include_results=True),
                # The team's own calendar link (W-7): shown here, made from here.
                calendar=team_calendar(request, self.team),
                calendar_action_url=reverse(
                    "portal:calendar",
                    kwargs={"slug": self.tournament.slug, "team_pk": self.team.pk},
                ),
                calendar_is_host=is_host(request.user, self.tournament),
                has_cabinet=team_cabinet_files(self.team).exists(),
            ),
        )


class TeamPortalCalendarView(TeamPortalMixin, View):
    """POST ``action`` = create / rotate / revoke the team's own calendar link, from its portal,
    as My teams does it: a team's feed is public-facing, so only a host replaces or turns it off
    (D-V3-8). Under the tournament lock, so an archived tournament refuses it."""

    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        from core.ical import links
        from core.ical.views import is_host

        action = request.POST.get("action")
        if action in ("rotate", "revoke") and not is_host(request.user, self.tournament):
            messages.error(
                request,
                "Only the organizers can replace or turn off a team's calendar link, because "
                "other people may be subscribed to it. Ask them if it has leaked.",
            )
            return redirect(portal_url(self.team))
        message = links.apply_action(
            action, self.tournament, "team", team=self.team, actor=request.user
        )
        if message is None:
            messages.error(request, "Choose what to do with the calendar link.")
        else:
            messages.success(request, message)
        return redirect(portal_url(self.team))
