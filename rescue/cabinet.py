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
both (``CapabilityRequiredMixin`` with ``Cap.RESCUE_TEAM_SERVICES``: hosts and the
rescue committee, the latter only in rescue leagues; the source gates cabinet at
``ACCESSLEVELS.ADMIN`` only); the team portal gets a
read-only merged view of "my league's folder + my own team's folder".

Deliberate improvements over the source, not silent parity: real upload
size limits (source has none beyond a bypassable client hint), a
``post_delete`` signal cleaning up storage (reuse of the ``RobotPhoto``
pattern) instead of the source's three-different-route ad hoc
``fs.unlink``. One quirk is *kept*, not fixed -- see
``TeamCabinetDownloadView``.
"""

import logging

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import models, transaction
from django.db.models import Count, Q
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views.generic import TemplateView, View

from core.models import League, Team
from rescue.portal import TeamPortalMixin, TeamServicesRequiredMixin

logger = logging.getLogger(__name__)


def cabinet_file_path(instance, filename):
    """media/cabinet/<tournament_id>/league/<league_id>/<filename> or
    .../team/<team_id>/<filename> -- mirrors ``soccer.robot_photo_path``."""
    if instance.league_id:
        return f"cabinet/{instance.tournament_id}/league/{instance.league_id}/{filename}"
    return f"cabinet/{instance.tournament_id}/team/{instance.team_id}/{filename}"


class CabinetFile(models.Model):
    """One uploaded file in a league's or a team's Cabinet folder.

    Exactly one of ``league``/``team`` is set: a league-scoped row is
    "bulk distribution" (every team in that league can read it via the
    team portal, and -- see ``TeamCabinetDownloadView`` -- so can any team
    elsewhere in the same tournament, a kept source quirk); a team-scoped
    row is "individual distribution" (only that team can read it).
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
                    models.Q(league__isnull=False, team__isnull=True)
                    | models.Q(league__isnull=True, team__isnull=False)
                ),
                name="cabinetfile_exactly_one_of_league_or_team",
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

    def clean(self):
        if bool(self.league_id) == bool(self.team_id):
            raise ValidationError("Set exactly one of league or team, never both or neither.")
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

    Mirrors ``soccer.models._delete_robot_photo_file`` exactly: Django
    never deletes FieldFile storage objects on model deletion, and rows
    are deleted through more paths than the UI (Django admin, FK
    cascades from League/Team/Tournament). The storage delete is
    deferred to ``transaction.on_commit`` so a delete inside a
    transaction that later rolls back never orphans a file for a row
    that ends up restored; storage errors are logged, not raised (an
    orphaned file is the benign failure mode).
    """
    if not instance.file:
        return
    storage, name = instance.file.storage, instance.file.name

    def _delete_file():
        try:
            storage.delete(name)
        except Exception:
            logger.warning("Failed to delete cabinet file %r from storage", name, exc_info=True)

    transaction.on_commit(_delete_file)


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


class CabinetCapabilityMixin(TeamServicesRequiredMixin):
    """Staff guard for every Cabinet view.

    The class-level check passes for anyone holding ``Cap.RESCUE_TEAM_SERVICES`` in some
    rescue league; ``require_folder_access`` then narrows it to the league a folder
    belongs to, so a non-host never reaches another sport's folder.
    """

    def require_folder_access(self, league):
        if not self.can_use_league(league):
            raise PermissionDenied(
                f"You do not manage cabinet folders for {league.name} in {self.tournament.name}."
            )


class CabinetBrowseView(CabinetCapabilityMixin, TemplateView):
    """Tournament-wide folder picker: one card per league, one card per
    team -- mirrors the source's two-grid ``admin.pug`` cabinet page.

    Tournament-scoped, not league-scoped: Cabinet spans every league in
    the tournament at once, unlike most other Rescue admin pages. Callers who are
    not hosts only get the folders of the leagues they hold the capability in.
    """

    template_name = "rescue/cabinet_browse.html"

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
        if not self.staff.everything:
            allowed = {league.pk for league in leagues if self.can_use_league(league)}
            leagues = [league for league in leagues if league.pk in allowed]
            teams = [team for team in teams if team.league_id in allowed]
        ctx.update({"tournament": self.tournament, "leagues": leagues, "teams": teams})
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
        if "abbrev" in self.kwargs:
            self.league = get_object_or_404(
                League, tournament=self.tournament, abbrev=self.kwargs["abbrev"].upper()
            )
            self.team = None
        else:
            self.team = get_object_or_404(
                Team, pk=self.kwargs["team_pk"], league__tournament=self.tournament
            )
            self.league = None
        self.require_folder_access(self.league or self.team.league)

    def get(self, request, *args, **kwargs):
        self._resolve_folder()
        return super().get(request, *args, **kwargs)

    def _folder_files(self):
        qs = CabinetFile.objects.filter(tournament=self.tournament)
        return qs.filter(league=self.league) if self.league else qs.filter(team=self.team)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "tournament": self.tournament,
                "league": self.league,
                "team": self.team,
                "files": self._folder_files().select_related("uploaded_by"),
                "form": kwargs.get("form") or CabinetFileUploadForm(),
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
        # Storage cleanup happens in CabinetFile's post_delete receiver,
        # which also covers admin deletes and FK cascades.
        cabinet_file.delete()
        messages.success(request, "File deleted.")
        return self._redirect_to_folder()

    def _upload(self, request):
        form = CabinetFileUploadForm(request.POST, request.FILES)
        if form.is_valid():
            upload = form.cleaned_data["file"]
            cabinet_file = CabinetFile(
                tournament=self.tournament,
                league=self.league,
                team=self.team,
                file=upload,
                original_name=upload.name,
                content_type=getattr(upload, "content_type", "") or "",
                size=upload.size,
                uploaded_by=request.user,
            )
            cabinet_file.save()
            messages.success(request, "File uploaded.")
            return self._redirect_to_folder()
        return self.render_to_response(self.get_context_data(form=form), status=400)

    def _redirect_to_folder(self):
        if self.league:
            return redirect(
                "rescue:cabinet_league", slug=self.tournament.slug, abbrev=self.league.abbrev
            )
        return redirect("rescue:cabinet_team", slug=self.tournament.slug, team_pk=self.team.pk)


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
        self.require_folder_access(cabinet_file.league or cabinet_file.team.league)
        try:
            return FileResponse(
                cabinet_file.file.open("rb"),
                filename=cabinet_file.original_name,
                as_attachment=True,
            )
        except FileNotFoundError as exc:
            raise Http404("Cabinet file is missing from storage.") from exc


# ---------------------------------------------------------------------------
# Team portal (read-only)
# ---------------------------------------------------------------------------


class TeamCabinetView(TeamPortalMixin, View):
    """Read-only merged listing of the team's own folder plus its
    league's broadcast folder -- one query instead of the source's two
    client-side fetches."""

    template_name = "rescue/cabinet_portal.html"

    def get(self, request, *args, **kwargs):
        files = (
            CabinetFile.objects.filter(Q(league=self.team.league) | Q(team=self.team))
            .select_related("league", "team")
            .order_by("-created_at")
        )
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "team": self.team,
                "profile": self.profile,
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
            CabinetFile.objects.filter(Q(team=self.team) | Q(league__tournament=self.tournament)),
            pk=kwargs["file_pk"],
        )
        try:
            return FileResponse(
                cabinet_file.file.open("rb"),
                filename=cabinet_file.original_name,
                as_attachment=True,
            )
        except FileNotFoundError as exc:
            raise Http404("Cabinet file is missing from storage.") from exc
