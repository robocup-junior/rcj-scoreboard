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

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models
from django.db.models import Count, Prefetch, Q
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

from core.models import League, Team
from core.roles import Cap
from core.storage import delete_storage_file_on_commit
from rescue.portal import TeamPortalMixin, TeamResourcesRequiredMixin


def cabinet_file_path(instance, filename):
    """media/cabinet/<tournament_id>/league/<league_id>/<filename> or
    .../team/<team_id>/<filename> -- mirrors ``soccer.robot_photo_path``."""
    if instance.league_id:
        return f"cabinet/{instance.tournament_id}/league/{instance.league_id}/{filename}"
    if instance.team_id:
        return f"cabinet/{instance.tournament_id}/team/{instance.team_id}/{filename}"
    return f"cabinet/{instance.tournament_id}/{instance.sport or 'everyone'}/{filename}"


class CabinetFile(models.Model):
    """One uploaded file in a league's or a team's Cabinet folder.

    A league-scoped row is "bulk distribution" (every team in that league can read it via
    the team portal, and -- see ``TeamCabinetDownloadView`` -- so can any team elsewhere in
    the same tournament, a kept source quirk); a team-scoped row is "individual
    distribution" (only that team can read it). Two wider folders (P-M4): a **sport** folder
    (``sport`` set, no league or team: every team of that sport) and the **Everyone** folder
    (nothing set: every team of the tournament).
    """

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="cabinet_files"
    )
    league = models.ForeignKey(
        "core.League",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="cabinet_files",
    )
    team = models.ForeignKey(
        "core.Team",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="cabinet_files",
    )
    #: A league type (``League.Type`` value) for a sport folder; blank otherwise.
    sport = models.CharField(max_length=16, blank=True, default="")
    file = models.FileField(upload_to=cabinet_file_path)
    original_name = models.CharField(max_length=255)
    content_type = models.CharField(max_length=100, blank=True, default="")
    size = models.PositiveBigIntegerField(default=0)
    # blank=True deviates from the migration plan's illustrative snippet
    # (which omits it) -- added to match soccer.RobotPhoto.uploaded_by,
    # the exact field this one is modeled on, so full_clean()/ModelForm
    # validation doesn't demand a value on legitimate uploaded_by=None
    # paths (Django admin, bulk/programmatic writes).
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(league__isnull=False, team__isnull=True, sport="")
                    | models.Q(league__isnull=True, team__isnull=False, sport="")
                    | models.Q(league__isnull=True, team__isnull=True)
                ),
                name="cabinetfile_one_folder",
            ),
        ]

    def __str__(self):
        return self.original_name

    def save(self, *args, **kwargs):
        # Django's save() skips validation; run the cross-field invariant
        # explicitly so it cannot persist via the programmatic path (fail
        # loudly), not only through forms/full_clean(). Mirrors
        # RobotPhoto.save()/Module.save().
        self.clean()
        super().save(*args, **kwargs)

    @property
    def folder(self) -> str:
        """``league``, ``team``, ``sport`` or ``everyone``."""
        if self.league_id:
            return "league"
        if self.team_id:
            return "team"
        return "sport" if self.sport else "everyone"

    def clean(self):
        if self.league_id and self.team_id:
            raise ValidationError("A file is in a league folder or a team folder, never both.")
        if self.sport and (self.league_id or self.team_id):
            raise ValidationError("A sport folder file has no league or team.")
        if self.sport and self.sport not in League.Type.values:
            raise ValidationError({"sport": "Unknown sport."})
        if (
            self.league_id
            and self.tournament_id
            and self.league.tournament_id != self.tournament_id
        ):
            raise ValidationError(
                {"league": "League must belong to the same tournament as the file."}
            )
        if (
            self.team_id
            and self.tournament_id
            and self.team.league.tournament_id != self.tournament_id
        ):
            raise ValidationError({"team": "Team must belong to the same tournament as the file."})


@receiver(post_delete, sender=CabinetFile)
def _delete_cabinet_file(sender, instance, **kwargs):
    """Remove the storage object when a CabinetFile row is deleted.

    Rows are deleted through more paths than the UI (Django admin, FK
    cascades from League/Team/Tournament), hence a signal receiver.
    """
    delete_storage_file_on_commit(instance.file, "cabinet file")


# ---------------------------------------------------------------------------
# Deferred import: rescue.forms imports CabinetFile from this module, and
# rescue.models imports CabinetFile from this module too (bottom of
# rescue/models.py, for migration autodetection). Importing rescue.forms
# at the top of this file would recurse back into a not-yet-defined
# CabinetFile while rescue.models is still mid-import; importing it here,
# after the class above is fully bound to this module's namespace, breaks
# the cycle.
# ---------------------------------------------------------------------------
from rescue.forms import CabinetFileUploadForm  # noqa: E402, I001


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
        from rescue.materials import materials_tabs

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
    from rescue.documents import DocumentConfig, items_for_team

    return DocumentConfig.objects.filter(
        Q(pk__in=items_for_team(team, on=True).values("pk")) | Q(league=team.league, enabled=True)
    ).exclude(requirement=DocumentConfig.Requirement.OFF)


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
