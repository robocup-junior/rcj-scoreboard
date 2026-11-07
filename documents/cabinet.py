"""Cabinet: team file repository.

Source CMS surface: ``/api/cabinet``, ``/admin/:id/cabinet`` (host, two-grid
league/team folder picker -- ``admin.pug``), plus team-facing cabinet pages
reachable from the team's ``mypage``. Migration plan Phase 4/5, section
"B. Cabinet -- team file repository".

The source has **no Mongoose model at all**: files are listed live off the
filesystem with zero persisted metadata (no size, uploader, or timestamp;
a same-name re-upload silently overwrites). This port persists
``CabinetFile`` rows instead, modeled directly on ``soccer.RobotPhoto`` +
``RobotPhotoServeView``/``RobotPhotoUploadView``/``RobotPhotoDeleteView``
(``soccer/models.py``, ``soccer/inspection_views.py``) rather than reading
the filesystem live.

Two folder kinds share one flat namespace: per-**league** ("bulk
distribution", every team in that league can read it) and per-**team**
("individual distribution", only that team can read it). Staff views manage
both (``CapabilityRequiredMixin`` with ``Cap.TEAM_RESOURCES``: hosts and the
committee of each sport, the latter only in the leagues of their sport; the source gates cabinet at
``ACCESSLEVELS.ADMIN`` only); the team portal gets a
read-only merged view of "my league's folder + my own team's folder".

Deliberate improvements over the source, not silent parity: real upload
size limits (source has none beyond a bypassable client hint), a
``post_delete`` signal cleaning up storage (reuse of the ``RobotPhoto``
pattern) instead of the source's three-different-route ad hoc
``fs.unlink``. One quirk is *kept*, not fixed -- see
``TeamCabinetDownloadView``.
"""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Prefetch, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

from core.models import League, Team
from core.roles import Cap
from documents.forms import CabinetFileUploadForm
from documents.models import CabinetFile
from documents.portal import TeamPortalMixin, TeamResourcesRequiredMixin

# ---------------------------------------------------------------------------
# Host views: browse (folder picker), folder (list/upload/delete), serve
# ---------------------------------------------------------------------------


class CabinetCapabilityMixin(TeamResourcesRequiredMixin):
    """Staff guard for every Cabinet view.

    The class-level check passes for anyone holding ``Cap.TEAM_RESOURCES`` in some
    league; ``require_folder_access`` then narrows it to the league a folder
    belongs to, so a non-host never reaches another sport's folder.
    """

    def require_folder_access(self, league):
        if not self.can_use_league(league):
            raise PermissionDenied(
                f"You do not manage cabinet folders for {league.name} in {self.tournament.name}."
            )

    def can_use_everyone(self):
        """The Everyone folder is for hosts only (MAT-12 c)."""
        return self.staff.everything

    def can_use_sport(self, sport):
        """A sport folder: hosts and that sport's committee (MAT-13 a)."""
        return sport in League.Type.values and Cap.TEAM_RESOURCES in self.staff.caps(sport=sport)

    def require_sport_access(self, sport):
        if sport not in League.Type.values:
            raise Http404
        if not self.can_use_sport(sport):
            raise PermissionDenied(f"You do not manage the {sport} cabinet folder.")


class CabinetBrowseView(CabinetCapabilityMixin, TemplateView):
    """Folder picker of one sport's page: the Everyone folder (hosts), the sport's own folder,
    one card per league and one per team of that sport -- mirrors the source's two-grid
    ``admin.pug`` cabinet page.

    The Rescue page lists the Rescue leagues and teams; the Soccer page
    (``materials:cabinet_browse``) the Soccer ones (N125: each sport's page lists only its
    own leagues). Callers who are not hosts only get the folders they hold the capability in.
    """

    template_name = "rescue/cabinet_browse.html"
    #: ``None`` on the Rescue page: every league type except Soccer.
    page_sport = None

    def _on_page(self, league):
        if self.page_sport:
            return league.league_type == self.page_sport
        return league.league_type != League.Type.SOCCER

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = list(
            self.tournament.leagues.order_by("order", "name").annotate(
                cabinet_file_count=Count("cabinet_files")
            )
        )
        teams = list(
            Team.objects.filter(league__tournament=self.tournament)
            .select_related("league")
            .annotate(cabinet_file_count=Count("cabinet_files"))
            .order_by("league__order", "league__name", "name")
        )
        leagues = [lg for lg in leagues if self._on_page(lg) and self.can_use_league(lg)]
        allowed = {league.pk for league in leagues}
        teams = [team for team in teams if team.league_id in allowed]
        sport = self.page_sport or League.Type.RESCUE
        files = CabinetFile.objects.filter(tournament=self.tournament, league=None, team=None)
        ctx.update(
            {
                "tournament": self.tournament,
                "leagues": leagues,
                "teams": teams,
                "sport": sport,
                "sport_label": League.Type(sport).label,
                "everyone_folder": self.can_use_everyone(),
                "everyone_count": files.filter(sport="").count(),
                "sport_folder": self.can_use_sport(sport),
                "sport_count": files.filter(sport=sport).count(),
            }
        )
        return ctx


class SoccerCabinetBrowseView(CabinetBrowseView):
    """The Soccer page is also the "Shared files" tab of the materials area (MAT-C), so it carries
    that area's tab bar for anyone who can open the other tabs."""

    page_sport = League.Type.SOCCER

    def get_context_data(self, **kwargs):
        from documents.hub import materials_tabs

        ctx = super().get_context_data(**kwargs)
        if Cap.DOCS_CONFIGURE in self.staff.caps(None, League.Type.SOCCER):
            ctx["tabs"] = materials_tabs(self.tournament, "files")
        return ctx


class CabinetFolderView(CabinetCapabilityMixin, TemplateView):
    """One league's or one team's Cabinet folder: file list (size/
    uploader/date), upload (multipart POST), delete (POST).

    Registered at two URLs -- ``cabinet/league/<abbrev>/`` resolves
    ``self.league``, ``cabinet/team/<team_pk>/`` resolves ``self.team``;
    exactly one is set per request, matching CabinetFile's own
    exactly-one-of invariant. Delete shares the folder's POST endpoint
    (discriminated by a ``delete`` field) rather than a fourth route,
    since the assignment's route inventory only lists three staff routes.
    """

    template_name = "rescue/cabinet_folder.html"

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
                raise PermissionDenied("Only hosts manage the Everyone cabinet folder.")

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
                "folder_teams": self.league.teams.select_related("league__tournament")
                if self.league
                else [],
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        self._resolve_folder()
        delete_pk = request.POST.get("delete")
        if delete_pk:
            return self._delete(request, delete_pk)
        return self._upload(request)

    def _delete(self, request, delete_pk):
        cabinet_file = get_object_or_404(self._folder_files(), pk=delete_pk)
        items = list(cabinet_file.linked_by_items.select_related("league"))
        if items and not request.POST.get("confirm"):
            # A file that item descriptions link to goes only after a red confirmation naming
            # the items (their links would stop working).
            return render(
                request,
                "rescue/cabinet_delete_confirm.html",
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
        messages.success(request, "File deleted.")
        return self._redirect_to_folder()

    def _upload(self, request):
        form = CabinetFileUploadForm(request.POST, request.FILES)
        if form.is_valid():
            upload = form.cleaned_data["file"]
            CabinetFile.objects.create(
                tournament=self.tournament,
                league=self.league,
                team=self.team,
                sport=self.sport,
                file=upload,
                original_name=upload.name,
                content_type=upload.content_type or "",
                size=upload.size,
                uploaded_by=request.user,
            )
            messages.success(request, "File uploaded.")
            return self._redirect_to_folder()
        return self.render_to_response(self.get_context_data(form=form), status=400)

    def _redirect_to_folder(self):
        slug = self.tournament.slug
        if self.league:
            return redirect("rescue:cabinet_league", slug=slug, abbrev=self.league.abbrev)
        if self.team:
            return redirect("rescue:cabinet_team", slug=slug, team_pk=self.team.pk)
        if self.sport:
            return redirect("rescue:cabinet_sport", slug=slug, sport=self.sport)
        return redirect("rescue:cabinet_everyone", slug=slug)


def _file_response(cabinet_file):
    try:
        return FileResponse(
            cabinet_file.file.open("rb"),
            filename=cabinet_file.original_name,
            as_attachment=True,
        )
    except FileNotFoundError as exc:
        raise Http404("Cabinet file is missing from storage.") from exc


class CabinetServeView(CabinetCapabilityMixin, View):
    """Stream a Cabinet file to staff. Mirrors RobotPhotoServeView: a
    direct MEDIA_URL link would bypass authorization entirely, and
    production has no media route outside DEBUG.

    Served ``as_attachment`` (unlike RobotPhotoServeView, which serves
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
            raise PermissionDenied("Only hosts manage the Everyone cabinet folder.")
        return _file_response(cabinet_file)


# ---------------------------------------------------------------------------
# Team portal (read-only)
# ---------------------------------------------------------------------------


def _items_on_for(team):
    """The items of the team's league that are on: what a file is "Used by" for this team."""
    from documents.models import Document, items_for_team

    return Document.objects.filter(
        Q(pk__in=items_for_team(team, on=True).values("pk")) | Q(league=team.league, enabled=True)
    ).exclude(requirement=Document.Requirement.OFF)


def _wide_folders(team):
    """The Everyone folder and the team's sport folder of the team's tournament."""
    return Q(tournament_id=team.league.tournament_id, league=None, team=None, sport="") | Q(
        tournament_id=team.league.tournament_id,
        league=None,
        team=None,
        sport=team.league.league_type,
    )


class TeamCabinetView(TeamPortalMixin, View):
    """Read-only merged listing of the team's own folder plus its
    league's broadcast folder -- one query instead of the source's two
    client-side fetches."""

    template_name = "rescue/cabinet_portal.html"

    def get(self, request, *args, **kwargs):
        files = (
            CabinetFile.objects.filter(
                Q(league=self.team.league) | Q(team=self.team) | _wide_folders(self.team)
            )
            .select_related("league", "team")
            .prefetch_related(
                Prefetch(
                    "linked_by_items",
                    queryset=_items_on_for(self.team),
                    to_attr="team_items",
                )
            )
        )
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "team": self.team,
                "profile": self.profile,
                "portal_token": self.portal_token,
                "files": files,
            },
        )


class TeamCabinetDownloadView(TeamPortalMixin, View):
    """Portal-scoped download: streams a Cabinet file only if it belongs
    to the caller's own team folder, or to *any* league's broadcast
    folder in the caller's tournament.

    The league half is deliberately broader than "my own league" --
    mirrors the source's exact, recorded quirk-to-keep (migration plan
    Phase 4/5, Quirks catalogue): "any team token can browse any league's
    broadcast folder in the same tournament ... league folders are
    intentionally broadcast, team folders remain protected." Team-scoped
    files stay strictly per-caller; a foreign team's folder file 404s.
    """

    def get(self, request, *args, **kwargs):
        cabinet_file = get_object_or_404(
            CabinetFile.objects.filter(
                Q(team=self.team) | Q(league__tournament=self.tournament) | _wide_folders(self.team)
            ),
            pk=kwargs["file_pk"],
        )
        return _file_response(cabinet_file)
