"""Cabinet: the files staff hand out to teams.

Folders: per league (every team of the league reads it), per team (only that team), per sport
(every team of the sport) and Everyone (hosts only). Staff manage them with
``Cap.TEAM_RESOURCES`` (hosts, and each sport's committee in its own leagues). Uploads have
size limits, and a ``post_delete`` signal removes the stored file. A team reads what it can see
read-only in its portal (the bottom of this module).
"""

from dataclasses import dataclass

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin
from core.models import League, Team, Tournament
from core.roles import Cap
from core.sports import CABINET_LIST
from core.web.saved_filters import clean_text
from core.web.sport_pages import SportPagesMixin
from documents.file_serving import open_or_404
from documents.forms import CabinetFileUploadForm
from documents.models import CabinetFile
from documents.portal import TeamPortalMixin, files_for_visitor, mark_files_seen


@dataclass(frozen=True)
class Folder:
    """One Cabinet folder: a league's, a team's, a sport's or, with only the tournament,
    Everyone. The one place that knows what a folder holds and who may use it."""

    tournament: Tournament
    league: League | None = None
    team: Team | None = None
    sport: str = ""

    @classmethod
    def of(cls, file):
        """The folder ``file`` is in."""
        return cls(file.tournament, file.league, file.team, file.sport)

    @property
    def label(self) -> str:
        if self.league:
            return self.league.abbrev
        if self.team:
            return self.team.name
        return f"All {League.Type(self.sport).label} teams" if self.sport else "Everyone"

    @property
    def _owner(self):
        return self.team.league if self.team else self.league

    @property
    def refusal(self) -> str:
        """What someone reads who may not use the folder."""
        if league := self._owner:
            return f"You do not manage cabinet folders for {league.name} in {self.tournament.name}."
        if self.sport:
            return f"You do not manage the {self.sport} cabinet folder."
        return "Only hosts manage the Everyone cabinet folder."

    def allows(self, staff) -> bool:
        """Whether ``staff`` (a ``core.scopes.StaffSnapshot``) may use the folder: a league's and
        its teams' need the team-resources capability there, a sport's needs it in the sport,
        and Everyone is for hosts only."""
        if league := self._owner:
            return Cap.TEAM_RESOURCES in staff.caps(league)
        if self.sport:
            return Cap.TEAM_RESOURCES in staff.caps(sport=self.sport)
        return staff.everything

    def files(self):
        return CabinetFile.objects.filter(**vars(self))

    def add(self, upload, user) -> CabinetFile:
        return CabinetFile.from_upload(upload, user, **vars(self))


def visible_files(league, team=None):
    """The Cabinet files every team of ``league`` can see (the league's folder, its sport's and
    Everyone) and, with ``team``, that team's own."""
    wider = Q(
        tournament_id=league.tournament_id,
        league=None,
        team=None,
        sport__in=("", league.league_type),
    )
    own = Q(team=team) if team else Q()
    return CabinetFile.objects.filter(Q(league=league) | wider | own)


class CabinetCapabilityMixin(CapabilityRequiredMixin):
    """Staff guard for every Cabinet view.

    The class-level check passes for anyone holding ``Cap.TEAM_RESOURCES`` in some league;
    ``require`` then narrows it to one folder, so a non-host never reaches another sport's.
    """

    required_caps = Cap.TEAM_RESOURCES
    capability_sport = None

    def require(self, folder):
        if not folder.allows(self.staff):
            raise PermissionDenied(folder.refusal)
        return folder


class CabinetBrowseView(SportPagesMixin, CabinetCapabilityMixin, TemplateView):
    """Folder picker of one sport's page: the Everyone folder (hosts), the sport's own folder,
    one card per league and one per team of that sport.

    ``?sport=<league type>`` picks the sport's page (N125: each sport's page lists only its own
    leagues and teams); without it the page covers every sport, for hosts. Callers who are not
    hosts only get the folders they hold the capability in.
    """

    template_name = "cabinet/browse.html"

    def league_rows(self, sport):
        return super().league_rows(sport).annotate(cabinet_file_count=Count("cabinet_files"))

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues, sport = self.leagues(), self.sport
        allowed = {league.pk for league in leagues}
        spec, state = self.saved_filter(CABINET_LIST, league=self.clean_leagues, q=clean_text)
        q = state.values.get("q", "")
        picked = {league.pk for league in state.values.get("league", [])}
        everyone = Team.objects.filter(league__in=allowed)
        teams = list(
            everyone.filter(league__in=picked or allowed, name__icontains=q)
            .select_related("league")
            .annotate(cabinet_file_count=Count("cabinet_files"))
            .order_by("league__order", "league__name", "name")
        )
        everyone_folder = Folder(self.tournament)
        sport_folder = Folder(self.tournament, sport=sport)
        ctx.update(
            {
                "leagues": leagues,
                "teams": teams,
                "sport_label": League.Type(sport).label if sport else "",
                "q": q,
                **self.filter_bar(
                    spec,
                    state,
                    shown=len(teams),
                    total=everyone.count(),
                    noun="team",
                    q_label="Team",
                ),
                # A sport's page lists that sport's folders only; Everyone stays on the tournament page.
                "everyone_folder": everyone_folder.allows(self.staff) and not sport,
                "everyone_count": everyone_folder.files().count(),
                "sport_folder": bool(sport) and sport_folder.allows(self.staff),
                "sport_count": sport_folder.files().count() if sport else 0,
            }
        )
        return ctx


class CabinetFolderView(CabinetCapabilityMixin, TemplateView):
    """One Cabinet folder -- a league's, a team's, a sport's or Everyone -- chosen by the URL:
    the file list, upload (multipart POST) and delete (POST with a ``delete`` field)."""

    template_name = "cabinet/folder.html"

    @cached_property
    def folder(self) -> Folder:
        t, kwargs = self.tournament, self.kwargs
        if "abbrev" in kwargs:
            abbrev = kwargs["abbrev"].upper()
            folder = Folder(t, league=get_object_or_404(League, tournament=t, abbrev=abbrev))
        elif "team_pk" in kwargs:
            team = get_object_or_404(Team, pk=kwargs["team_pk"], league__tournament=t)
            folder = Folder(t, team=team)
        else:
            folder = Folder(t, sport=kwargs.get("sport", ""))
            if folder.sport and folder.sport not in League.Type.values:
                raise Http404
        return self.require(folder)

    def _folder_teams(self):
        """The teams listed on a league folder (its own) and on Everyone (all of them)."""
        if self.folder.team or self.folder.sport:
            return []
        teams = Team.objects.filter(league__tournament=self.tournament)
        if self.folder.league:
            teams = teams.filter(league=self.folder.league)
        return teams.select_related("league__tournament").order_by(
            "league__order", "league__name", "name"
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "tournament": self.tournament,
                "folder": self.folder,
                "files": self.folder.files()
                .select_related("uploaded_by")
                .prefetch_related("linked_by_items__league"),
                "form": kwargs.get("form") or CabinetFileUploadForm(),
                "folder_teams": self._folder_teams(),
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        folder = self.folder
        if delete_pk := request.POST.get("delete"):
            return self._delete(request, delete_pk)
        form = CabinetFileUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(form=form), status=400)
        folder.add(form.cleaned_data["file"], request.user)
        messages.success(request, "File uploaded.")
        return redirect(request.resolver_match.view_name, **self.kwargs)

    def _delete(self, request, delete_pk):
        cabinet_file = get_object_or_404(self.folder.files(), pk=parse_pk(delete_pk))
        items = list(cabinet_file.linked_by_items.select_related("league"))
        if items and not request.POST.get("confirm"):
            # A file that item descriptions link to goes only after a red confirmation naming
            # the items (their links would stop working).
            return render(
                request,
                "cabinet/delete_confirm.html",
                {
                    "tournament": self.tournament,
                    "file": cabinet_file,
                    "items": items,
                    "cancel_url": request.path,
                },
            )
        cabinet_file.delete()
        messages.success(request, "File deleted.")
        return redirect(request.resolver_match.view_name, **self.kwargs)


def _file_response(cabinet_file):
    return FileResponse(
        open_or_404(cabinet_file.file), filename=cabinet_file.original_name, as_attachment=True
    )


class CabinetServeView(CabinetCapabilityMixin, View):
    """Download a Cabinet file as staff. Always through this view: a MEDIA_URL link would bypass
    the folder's permissions, and production serves no media route."""

    def get(self, request, *args, **kwargs):
        cabinet_file = get_object_or_404(
            CabinetFile.objects.select_related("tournament", "league", "team__league"),
            pk=kwargs["file_pk"],
            tournament=self.tournament,
        )
        self.require(Folder.of(cabinet_file))
        return _file_response(cabinet_file)


# ---------------------------------------------------------------------------
# Team portal (read-only)
# ---------------------------------------------------------------------------


class TeamFilesView(TeamPortalMixin, View):
    """The Files tab: one plain list of every folder the team can see, newest first. A file is
    **New** for this visitor when it was added since they last opened this tab (per person: the
    team's other contacts keep their own mark)."""

    portal_tab = "files"
    template_name = "portal/files.html"

    def get(self, request, *args, **kwargs):
        opened = timezone.now()
        files = files_for_visitor(self.team, request.user)
        # Staff viewing as the team, and an archived tournament, leave no mark.
        if not self.view_as_team and not self.tournament.is_archived:
            mark_files_seen(request.user, self.team, opened)
        return render(request, self.template_name, self.portal_context(files=files))


class TeamCabinetDownloadView(TeamPortalMixin, View):
    """Portal-scoped download: streams a Cabinet file only if it is in the team's own folder,
    its league's folder, the Everyone folder or its sport's folder (what the portal lists)."""

    def get(self, request, *args, **kwargs):
        cabinet_file = get_object_or_404(
            visible_files(self.team.league, self.team), pk=kwargs["file_pk"]
        )
        return _file_response(cabinet_file)
