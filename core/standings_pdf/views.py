"""Organizer downloads and the tournament's shared standings sheet."""

from hashlib import sha256

from django.contrib import messages
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.text import slugify
from django.views import View

from core import league_apps
from core.archive import lock_tournament
from core.artwork_files import read
from core.concurrency import posted_token_matches, snapshot_token
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, StageScopedMixin
from core.models import Field, StandingsTemplate
from core.roles import Cap
from core.standings_pdf.render import Table, render_pdf, template_png, validate_box
from core.standings_pdf.signs import SIGN_FONTS, Sign, render_signs
from core.web.nav import NextUrlMixin, append_next
from core.web.responses import attachment

DEFAULT_BOX = (8, 18, 84, 74)
COORDINATES = ("Left", "Top", "Width", "Height")
STALE = "The tournament template changed since you opened this page."


def standings_tables(league, stage, caps, *, overall=False) -> list[Table]:
    """The printable league standings, one stage, or the staff-only Overall tab of Ranking."""
    if stage and stage.league_app != league.league_type:
        return []
    sport = league_apps.sport_app(league.league_type)
    return [t for t in sport.standings_tables(league, stage, caps, overall=overall) if t.rows]


def _fractions(box):
    return tuple(value / 100 for value in box)


def _coordinates(saved):
    """The placement fields, filled from the saved template or the default box."""
    return zip(COORDINATES, saved.box if saved else DEFAULT_BOX, strict=True)


def _saved(tournament):
    return StandingsTemplate.objects.filter(tournament=tournament).first()


def _token(tournament, saved, *, placement=True):
    """The saved sheet the page was built from: its artwork and, on the template editor, the
    placement it saves. A sign batch only reads the artwork."""
    if saved is None:
        return snapshot_token(tournament, None)
    return snapshot_token(tournament, [saved.digest, saved.box] if placement else saved.digest)


def _stale_reply(outcome="Nothing was saved."):
    return JsonResponse({"error": f"{STALE} {outcome}", "stale": True}, status=409)


def _artwork_response(saved):
    """The saved template's flattened artwork, for the editor's preview."""
    try:
        return FileResponse(saved.background.open("rb"), content_type="image/png")
    except FileNotFoundError:
        raise Http404("The artwork file is missing.") from None


def _template_data(request, saved):
    """``(file name, rendered page, its digest, the uploaded PDF)``: from the upload, else from
    the saved template (no PDF: it is stored already)."""
    upload = request.FILES.get("artwork")
    if upload:
        if upload.size > 10 * 1024 * 1024:
            raise ValueError("Choose a PDF up to 10 MB.")
        pdf = upload.read()
        image = template_png(pdf)
        return upload.name, image, sha256(image).hexdigest(), pdf
    if not saved:
        raise ValueError("Choose a single-page PDF first.")
    return saved.filename, read(saved.background), saved.digest, None


def _read_box(request, image):
    try:
        box = [float(request.POST.get(key.lower(), "")) for key in COORDINATES]
    except ValueError:
        raise ValueError("Enter all four percentages.") from None
    if not all(0 <= n <= 100 for n in box):
        raise ValueError("Use percentages between 0 and 100.")
    validate_box(image, _fractions(box))
    return box


class StandingsPDFView(NextUrlMixin, CapabilityRequiredMixin, LeagueScopedMixin, View):
    required_caps = Cap.TOURNAMENT_SETTINGS
    overall = False
    stage = None

    def get(self, request, **kwargs):
        ctx = self.get_context_data()
        mode = request.GET.get("download")
        saved = _saved(self.tournament)
        if mode == "artwork" and saved:
            return _artwork_response(saved)
        tables = standings_tables(
            self.league, self.stage, self.staff.caps(self.league), overall=self.overall
        )
        if tables and mode in ("plain", "branded"):
            if mode == "branded" and not saved:
                messages.error(request, "The tournament has no saved template.")
                return redirect(append_next(request.path, ctx["next_url"]))
            try:
                options = {}
                if mode == "branded":
                    options = {"background": read(saved.background), "box": _fractions(saved.box)}
                document = render_pdf(self.tournament.name, tables, **options)
            except ValueError as exc:
                messages.error(request, str(exc))
                # Leave the download address, so the editor's reload after a save shows the page.
                return redirect(append_next(request.path, ctx["next_url"]))
            label = self.stage.name if self.stage else ("overall" if self.overall else "standings")
            name = slugify(f"{self.league.abbrev}-{label}") or "standings"
            return attachment(document, "application/pdf", f"{name}.pdf")
        ctx.update(
            saved=saved,
            tables=tables,
            overall=self.overall,
            coordinates=_coordinates(saved),
            token=_token(self.tournament, saved),
        )
        return render(request, "standings_pdf/export.html", ctx)

    def post(self, request, **kwargs):
        # Resolve the full scope before changing the tournament-wide template.
        self.scope_context()
        action = request.POST.get("action")
        if action == "remove":
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                StandingsTemplate.objects.filter(tournament=self.tournament).delete()
            messages.success(request, "Removed the tournament's standings template.")
            return redirect(request.get_full_path())
        if action not in ("preview", "save"):
            return JsonResponse({"error": "Choose a template action."}, status=400)
        if action == "save" and not self._current(request):
            return _stale_reply()
        try:
            name, image, digest, pdf = _template_data(request, _saved(self.tournament))
            if action == "preview":
                return HttpResponse(image, content_type="image/png")
            box = _read_box(request, image)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            # Checked again under the lock: another host may have saved since the read above.
            if not self._current(request):
                return _stale_reply()
            saved = _saved(self.tournament) or StandingsTemplate(tournament=self.tournament)
            if pdf is not None:  # new files beside the old ones, which Activity still links
                saved.background.save("artwork.png", ContentFile(image), save=False)
                saved.original.save("original.pdf", ContentFile(pdf), save=False)
            saved.filename, saved.digest, saved.box = name, digest, box
            saved.save()
        messages.success(request, "Saved the standings template for all leagues and stages.")
        return JsonResponse({"ok": True})

    def _current(self, request):
        return posted_token_matches(_token(self.tournament, _saved(self.tournament)), request.POST)


class StageStandingsPDFView(StageScopedMixin, StandingsPDFView):
    pass


def _sign_groups(tournament):
    """The same ordered catalogue drives both the picker and the printed names."""
    kinds = {
        Field.Group.SOCCER: "Soccer field",
        Field.Group.RESCUE: "Rescue field",
        Field.Group.ROOM: "Room",
        Field.Group.OTHER: "Location",
    }
    groups = {label: {} for label in Field.Group.labels}
    for field in tournament.fields.all():
        group = groups[field.get_group_display()]
        group[f"field-{field.pk}"] = Sign(kinds[field.group], field.name)
    groups["Leagues"] = {
        f"league-{league.pk}": Sign("League", league.name) for league in tournament.leagues.all()
    }
    return {label: signs for label, signs in groups.items() if signs}


class VenueSignsView(NextUrlMixin, CapabilityRequiredMixin, View):
    """Use the tournament sheet or a one-off upload without editing the saved template."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    allow_when_archived = True  # POST renders a preview or a download, never a write.

    def get(self, request, **kwargs):
        saved = _saved(self.tournament)
        if request.GET.get("download") == "artwork":
            if saved is None:
                raise Http404("The tournament has no saved template.")
            return _artwork_response(saved)
        groups = _sign_groups(self.tournament)
        ctx = self.get_context_data(
            saved=saved,
            coordinates=_coordinates(saved),
            choices=[
                (label, [(key, sign.name) for key, sign in signs.items()])
                for label, signs in groups.items()
            ],
            fonts=SIGN_FONTS,
            token=_token(self.tournament, saved, placement=False),
            sign_kinds={key: sign.kind for signs in groups.values() for key, sign in signs.items()},
        )
        return render(request, "standings_pdf/signs.html", ctx)

    def post(self, request, **kwargs):
        action = request.POST.get("action")
        if action not in ("preview", "plain", "branded"):
            return JsonResponse({"error": "Choose a sign format."}, status=400)
        try:
            options = {}
            if action != "plain":
                saved = _saved(self.tournament)
                current = _token(self.tournament, saved, placement=False)
                if "artwork" not in request.FILES and not posted_token_matches(
                    current, request.POST
                ):
                    return _stale_reply("Nothing was printed.")
                _, image, _, _ = _template_data(request, saved)
                if action == "preview":
                    return HttpResponse(image, content_type="image/png")
                options = {"background": image, "box": _fractions(_read_box(request, image))}
            selected = set(request.POST.getlist("sign"))
            catalogue = _sign_groups(self.tournament)
            signs = {key: sign for group in catalogue.values() for key, sign in group.items()}
            if selected - signs.keys():
                raise ValueError("A sign is no longer available. Reload the page and try again.")
            batch = [sign for key, sign in signs.items() if key in selected]
            for key in ("font", "name_color", "accent_color"):
                if key in request.POST:
                    options[key] = request.POST[key]
            document = render_signs(self.tournament.name, batch, **options)
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        return attachment(document, "application/pdf", "venue-signs.pdf")
