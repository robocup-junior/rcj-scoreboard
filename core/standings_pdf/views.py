"""Organizer downloads and the tournament's shared standings sheet."""

from hashlib import sha256

from django.contrib import messages
from django.db import transaction
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.text import slugify
from django.views import View

from core.archive import lock_tournament
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, StageScopedMixin
from core.models import StandingsTemplate
from core.roles import Cap
from core.standings_pdf.render import render_pdf, template_png, validate_box
from core.standings_pdf.tables import standings_tables
from core.web.nav import NextUrlMixin, append_next

DEFAULT_BOX = (8, 18, 84, 74)
COORDINATES = ("Left", "Top", "Width", "Height")
STALE = "Someone replaced the artwork after you opened this page. Reload to place the table on it."


def _fractions(box):
    return tuple(value / 100 for value in box)


def _template_data(request, saved):
    upload = request.FILES.get("artwork")
    if upload:
        if upload.size > 10 * 1024 * 1024:
            raise ValueError("Choose a PDF up to 10 MB.")
        image = template_png(upload.read())
        return upload.name, image, sha256(image).hexdigest()
    if not saved:
        raise ValueError("Choose a single-page PDF first.")
    if request.POST.get("digest") != saved.digest:
        raise ValueError(STALE)
    return saved.filename, bytes(saved.background), saved.digest


class StandingsPDFView(NextUrlMixin, CapabilityRequiredMixin, LeagueScopedMixin, View):
    required_caps = Cap.TOURNAMENT_SETTINGS
    overall = False
    stage = None

    def get(self, request, **kwargs):
        ctx = self.get_context_data()
        mode = request.GET.get("download")
        templates = StandingsTemplate.objects.filter(tournament=self.tournament)
        if mode not in ("artwork", "branded"):
            templates = templates.defer("background")
        saved = templates.first()
        if mode == "artwork" and saved:
            return HttpResponse(bytes(saved.background), content_type="image/png")
        tables = standings_tables(
            self.league, self.stage, self.staff.caps(self.league), overall=self.overall
        )
        if tables and mode in ("plain", "branded"):
            if mode == "branded" and not saved:
                messages.error(request, "The tournament has no saved template.")
                return redirect(append_next(request.path, ctx["next_url"]))
            options = {}
            if mode == "branded":
                options = {"background": bytes(saved.background), "box": _fractions(saved.box)}
            try:
                document = render_pdf(self.tournament.name, tables, **options)
            except ValueError as exc:
                messages.error(request, str(exc))
                # Leave the download address, so the editor's reload after a save shows the page.
                return redirect(append_next(request.path, ctx["next_url"]))
            label = self.stage.name if self.stage else ("overall" if self.overall else "standings")
            name = slugify(f"{self.league.abbrev}-{label}") or "standings"
            return HttpResponse(
                document,
                content_type="application/pdf",
                headers={"Content-Disposition": f'attachment; filename="{name}.pdf"'},
            )
        ctx.update(
            saved=saved,
            tables=tables,
            overall=self.overall,
            coordinates=zip(COORDINATES, saved.box if saved else DEFAULT_BOX, strict=True),
        )
        return render(request, "standings_pdf/export.html", ctx)

    def post(self, request, **kwargs):
        # Resolve the full scope before changing the tournament-wide template.
        self.scope_context()
        action = request.POST.get("action")
        templates = StandingsTemplate.objects.filter(tournament=self.tournament)
        if action == "remove":
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                templates.delete()
            messages.success(request, "Removed the tournament's standings template.")
            return redirect(request.get_full_path())
        if action not in ("preview", "save"):
            return JsonResponse({"error": "Choose a template action."}, status=400)
        try:
            name, image, digest = _template_data(request, templates.first())
            if action == "preview":
                return HttpResponse(image, content_type="image/png")
            try:
                box = [float(request.POST.get(key.lower(), "")) for key in COORDINATES]
            except ValueError:
                raise ValueError("Enter all four percentages.") from None
            if not all(0 <= n <= 100 for n in box):
                raise ValueError("Use percentages between 0 and 100.")
            validate_box(image, _fractions(box))
        except ValueError as exc:
            return JsonResponse({"error": str(exc)}, status=400)
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            # Checked again under the lock: another host may have saved since the read above.
            if "artwork" not in request.FILES and not templates.filter(digest=digest).exists():
                return JsonResponse({"error": STALE}, status=400)
            StandingsTemplate.objects.update_or_create(
                tournament=self.tournament,
                defaults={"filename": name, "background": image, "digest": digest, "box": box},
            )
        messages.success(request, "Saved the standings template for all leagues and stages.")
        return JsonResponse({"ok": True})


class StageStandingsPDFView(StageScopedMixin, StandingsPDFView):
    pass
