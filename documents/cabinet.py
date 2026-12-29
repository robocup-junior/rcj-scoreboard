"""Cabinet: the files staff hand out to teams.

Folders: per league (every team of the league reads it), per team (only that team), per sport
(every team of the sport) and Everyone (hosts only). Staff manage them with
``Cap.TEAM_RESOURCES`` (hosts, and each sport's committee in its own leagues). Uploads have
size limits, and a ``post_delete`` signal removes the stored file. A team reads what it can see
read-only in its portal (the bottom of this module).
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin
from core.models import League, Team
from core.roles import Cap
from core.scopes import leagues_for
from core.sports import CABINET_LIST
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from documents.forms import CabinetFileUploadForm
from documents.models import CabinetFile
from documents.portal import TeamPortalMixin, files_for_visitor, mark_files_seen


class FolderRules:
    """Who may use which Cabinet folder, for any view with ``self.staff``: the one place the
    rule lives (the Cabinet pages and the document editor's file picker both ask it)."""

    def can_use_league(self, league):
        """A league's folder (and its teams'): who holds the team-resources capability there."""
        return Cap.TEAM_RESOURCES in self.staff.caps(league)

    def can_use_everyone(self):
        """The Everyone folder is for hosts only."""
        return self.staff.everything

    def can_use_sport(self, sport):
        """A sport folder: hosts and that sport's committee."""
        return sport in League.Type.values and Cap.TEAM_RESOURCES in self.staff.caps(sport=sport)


class CabinetCapabilityMixin(FolderRules, CapabilityRequiredMixin):
    """Staff guard for every Cabinet view.

    The class-level check passes for anyone holding ``Cap.TEAM_RESOURCES`` in some
    league; ``require_folder_access`` then narrows it to the league a folder
    belongs to, so a non-host never reaches another sport's folder.
    """

    required_caps = Cap.TEAM_RESOURCES
    capability_sport = None

    def require_folder_access(self, league):
        if not self.can_use_league(league):
            raise PermissionDenied(
                _("You do not manage cabinet folders for %(league)s in %(tournament)s.")
                % {"league": league.name, "tournament": self.tournament.name}
            )

    def require_sport_access(self, sport):
        if sport not in League.Type.values:
            raise Http404
        if not self.can_use_sport(sport):
            raise PermissionDenied(
                _("You do not manage the %(sport)s cabinet folder.") % {"sport": sport}
            )


class CabinetBrowseView(CabinetCapabilityMixin, TemplateView):
    """Folder picker of one sport's page: the Everyone folder (hosts), the sport's own folder,
    one card per league and one per team of that sport.

    ``?sport=<league type>`` picks the sport's page (N125: each sport's page lists only its own
    leagues and teams); without it the page covers every sport, for hosts. Callers who are not
    hosts only get the folders they hold the capability in.
    """

    template_name = "cabinet/browse.html"

    @cached_property
    def page_sport(self):
        sport = self.request.GET.get("sport")
        return sport if sport in League.Type.values else None

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = list(
            leagues_for(self.request.user, self.tournament, Cap.TEAM_RESOURCES, self.page_sport)
            .order_by("order", "name")
            .annotate(cabinet_file_count=Count("cabinet_files"))
        )
        allowed = {league.pk for league in leagues}
        sport = self.page_sport or ""
        spec = FilterSpec(
            key=sport_key(CABINET_LIST, sport),
            fields={"league": leagues_cleaner(self.tournament, within=allowed), "q": clean_text},
            multi=frozenset({"league"}),
            carry=("sport",),
        )
        state = resolve_filters(self.request, self.tournament, spec)
        q = state.values.get("q", "")
        picked = {league.pk for league in state.values.get("league", [])}
        everyone = Team.objects.filter(league__in=allowed)
        teams = list(
            everyone.filter(league__in=picked or allowed, name__icontains=q)
            .select_related("league")
            .annotate(cabinet_file_count=Count("cabinet_files"))
            .order_by("league__order", "league__name", "name")
        )
        files = CabinetFile.objects.filter(tournament=self.tournament, league=None, team=None)
        ctx.update(
            {
                "tournament": self.tournament,
                "leagues": leagues,
                "teams": teams,
                "sport": sport,
                "sport_label": League.Type(sport).label if sport else "",
                "q": q,
                "league_groups": league_filter_groups(leagues),
                "selected_leagues": sorted(picked),
                **filter_bar_context(
                    spec,
                    state,
                    shown=len(teams),
                    total=everyone.count(),
                    noun="team",
                    q_label=_("Team"),
                ),
                # A sport's page lists that sport's folders only; Everyone stays on the tournament page.
                "everyone_folder": self.can_use_everyone() and not sport,
                "everyone_count": files.filter(sport="").count(),
                "sport_folder": bool(sport) and self.can_use_sport(sport),
                "sport_count": files.filter(sport=sport).count() if sport else 0,
            }
        )
        return ctx


class CabinetFolderView(CabinetCapabilityMixin, TemplateView):
    """One Cabinet folder -- a league's, a team's, a sport's or Everyone -- chosen by the URL:
    the file list, upload (multipart POST) and delete (POST with a ``delete`` field)."""

    template_name = "cabinet/folder.html"

    def _resolve_folder(self):
        self.league = self.team = None
        self.sport = ""
        self.everyone = False
        if "abbrev" in self.kwargs:
            self.league = get_object_or_404(
                League, tournament=self.tournament, abbrev=self.kwargs["abbrev"].upper()
            )
            self.require_folder_access(self.league)
        elif "team_pk" in self.kwargs:
            self.team = get_object_or_404(
                Team, pk=self.kwargs["team_pk"], league__tournament=self.tournament
            )
            self.require_folder_access(self.team.league)
        elif "sport" in self.kwargs:
            self.sport = self.kwargs["sport"]
            self.require_sport_access(self.sport)
        else:
            self.everyone = True
            if not self.can_use_everyone():
                raise PermissionDenied(_("Only hosts manage the Everyone cabinet folder."))

    def get(self, request, *args, **kwargs):
        self._resolve_folder()
        return super().get(request, *args, **kwargs)

    def _folder_files(self):
        qs = CabinetFile.objects.filter(tournament=self.tournament)
        if self.league:
            return qs.filter(league=self.league)
        if self.team:
            return qs.filter(team=self.team)
        return qs.filter(league=None, team=None, sport=self.sport)

    def _folder_teams(self):
        """The teams listed on a league folder (its own) and on Everyone (all of them)."""
        if self.league:
            teams = self.league.teams.all()
        elif self.everyone:
            teams = Team.objects.filter(league__tournament=self.tournament)
        else:
            return []
        return teams.select_related("league__tournament").order_by(
            "league__order", "league__name", "name"
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "tournament": self.tournament,
                "league": self.league,
                "team": self.team,
                "sport": self.sport,
                "sport_label": League.Type(self.sport).label if self.sport else "",
                "everyone": self.everyone,
                "files": self._folder_files()
                .select_related("uploaded_by")
                .prefetch_related("linked_by_items__league"),
                "form": kwargs.get("form") or CabinetFileUploadForm(),
                "folder_teams": self._folder_teams(),
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        self._resolve_folder()
        delete_pk = request.POST.get("delete")
        if delete_pk:
            if parse_pk(delete_pk) is None:
                raise Http404
            return self._delete(request, parse_pk(delete_pk))
        return self._upload(request)

    def _delete(self, request, delete_pk):
        cabinet_file = get_object_or_404(self._folder_files(), pk=delete_pk)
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
                    "cancel_url": self.request.path,
                },
            )
        # Storage cleanup happens in CabinetFile's post_delete receiver,
        # which also covers admin deletes and FK cascades.
        cabinet_file.delete()
        messages.success(request, _("File deleted."))
        return self._redirect_to_folder()

    def _upload(self, request):
        form = CabinetFileUploadForm(request.POST, request.FILES)
        if form.is_valid():
            CabinetFile.from_upload(
                form.cleaned_data["file"],
                request.user,
                tournament=self.tournament,
                league=self.league,
                team=self.team,
                sport=self.sport,
            )
            messages.success(request, _("File uploaded."))
            return self._redirect_to_folder()
        return self.render_to_response(self.get_context_data(form=form), status=400)

    def _redirect_to_folder(self):
        slug = self.tournament.slug
        if self.league:
            return redirect("cabinet:league", slug=slug, abbrev=self.league.abbrev)
        if self.team:
            return redirect("cabinet:team", slug=slug, team_pk=self.team.pk)
        if self.sport:
            return redirect("cabinet:sport", slug=slug, sport=self.sport)
        return redirect("cabinet:everyone", slug=slug)


def _file_response(cabinet_file):
    try:
        return FileResponse(
            cabinet_file.file.open("rb"),
            filename=cabinet_file.original_name,
            as_attachment=True,
        )
    except FileNotFoundError as exc:
        raise Http404("Cabinet file is missing from storage.") from exc  # not translated


class CabinetServeView(CabinetCapabilityMixin, View):
    """Stream a Cabinet file to staff. Mirrors PhotoServeView: a
    direct MEDIA_URL link would bypass authorization entirely, and
    production has no media route outside DEBUG.

    Served ``as_attachment`` (unlike PhotoServeView, which serves
    photos inline): Cabinet is a general file drop (docs/zips/media), not
    a gallery, so a download prompt with the original filename is the
    right default.
    """

    def get(self, request, *args, **kwargs):
        cabinet_file = get_object_or_404(
            CabinetFile.objects.select_related("league", "team__league"),
            pk=kwargs["file_pk"],
            tournament=self.tournament,
        )
        if cabinet_file.league_id or cabinet_file.team_id:
            self.require_folder_access(cabinet_file.league or cabinet_file.team.league)
        elif cabinet_file.sport:
            self.require_sport_access(cabinet_file.sport)
        elif not self.can_use_everyone():
            raise PermissionDenied(_("Only hosts manage the Everyone cabinet folder."))
        return _file_response(cabinet_file)


# ---------------------------------------------------------------------------
# Team portal (read-only)
# ---------------------------------------------------------------------------


def league_scope(tournament_id, league_id, sport):
    """The Cabinet files a league's scope can see: its league's folder, the Everyone folder and
    ``sport``'s folder (of the tournament). A rule change (a new kind of folder) lands here."""
    return Q(league_id=league_id) | Q(
        tournament_id=tournament_id, league=None, team=None, sport__in=("", sport)
    )


def team_cabinet_files(team):
    """The Cabinet files ``team`` can see: its own folder, its league's, its sport's and Everyone."""
    league = team.league
    return CabinetFile.objects.filter(
        league_scope(league.tournament_id, league.pk, league.league_type) | Q(team=team)
    )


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
        cabinet_file = get_object_or_404(team_cabinet_files(self.team), pk=kwargs["file_pk"])
        return _file_response(cabinet_file)
