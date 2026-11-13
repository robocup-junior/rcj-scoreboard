"""The pages of one document: settings, files, delete, reset, results and the team import."""

import json
from urllib.parse import urlencode

from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, TournamentScopedMixin
from core.models import League, Team
from core.nav import safe_next_url
from core.roles import Cap
from documents.blocks import (
    CABINET_LINK_RE,
    builder_can_load,
    choice_keys,
    choice_labels,
    choice_questions,
)
from documents.forms import CabinetFileUploadForm, DocumentForm
from documents.models import (
    DOCUMENT_FILE_QUESTION_TYPES,
    CabinetFile,
    Document,
    ReviewBlock,
    Submission,
    SubmissionVersion,
)
from documents.rubric import PostedRubric, points_line, rubric_seed, sync_review_blocks
from documents.scope import leagues_for
from documents.scoring import document_max_points
from documents.tabs import TOURNAMENT_BASE, document_tabs, editor_tab, settings_path
from documents.types import PARTS, update_from_template

PART_NAMES = {"general": "general settings", "blocks": "blocks", "rubric": "rubric"}


def updated_from_template(request, config, parts=PARTS):
    """Run "Update from template" on ``parts`` of ``config`` and say so, with the reviewer
    assignments it removed. The editor's dialogs and the hub's confirmation page both end
    here."""
    removed = update_from_template(config, parts)
    note = (
        f" {removed} reviewer assignment(s) of blocks that are gone were removed."
        if removed
        else ""
    )
    if parts == PARTS:
        messages.success(request, f"{config.name} was updated from its template.{note}")
    else:
        messages.success(
            request,
            f"Updated the {' and '.join(PART_NAMES[p] for p in parts)} of {config.name} "
            f"from its template.{note}",
        )


def scope_files(config):
    """The Cabinet files an item can attach: its league's folder, the Everyone folder and its
    sport's folder."""
    return CabinetFile.objects.filter(tournament_id=config.tournament_id).filter(
        Q(league=None, team=None, sport="")
        | Q(league_id=config.league_id)
        | Q(league=None, team=None, sport=config.league.league_type)
    )


def sync_linked_files(config):
    """Rebuild ``config.linked_files`` from the Cabinet links in its description. Only files of
    the item's scope count; anything else in the text stays a dead link."""
    wanted = {int(pk) for pk in CABINET_LINK_RE.findall(config.description or "")}
    config.linked_files.set(scope_files(config).filter(pk__in=wanted))


def builder_seed(saved, form, field):
    """``(builder_blocks, raw_blocks_json)`` for the block builder of a settings page.

    Seed the builder from the submitted blocks on an invalid POST so a failed save does not
    discard the host's unsaved edits. JSON the builder cannot load falls back to the saved
    blocks: the builder would start empty, and saving that empty builder writes `[]`. The
    submitted text then reopens in the raw JSON editor so the host can fix it instead of
    retyping it. A save made from the raw editor (``blocks_editor=json``, set by the builder's
    submit handler) also reopens there even when the builder could load it: the builder keeps
    only the keys it models, so loading would silently drop any extra keys the host typed on
    the next save. ``field`` is the name of the posted JSON field."""
    builder_blocks = saved
    raw_blocks_json = None
    if not form.is_bound and not builder_can_load(saved):
        # Saved blocks the builder cannot read open in the raw editor, not as a blank builder
        # whose next save would write ``[]`` (V4-23).
        raw_blocks_json = json.dumps(saved, indent=2)
    if form.is_bound:
        raw = form.data.get(field) or ""
        try:
            # Parse like ``clean_blocks_json``: blank means no blocks.
            submitted = json.loads(raw.strip() or "[]")
        except json.JSONDecodeError:
            submitted = None
        from_raw_editor = form.data.get("blocks_editor") == "json"
        if not from_raw_editor and builder_can_load(submitted):
            builder_blocks = submitted
        else:
            raw_blocks_json = raw
    return builder_blocks, raw_blocks_json


class DocumentScopedMixin(CapabilityRequiredMixin, LeagueScopedMixin):
    """A view of one document of the URL's league: ``item_or_404`` is the row, or a 404 when the
    league has no such document (a caller who configures another sport's league never gets here:
    the league mixin refuses it first)."""

    required_caps = Cap.DOCS_CONFIGURE

    @cached_property
    def config(self):
        config = (
            Document.objects.filter(league=self.league, pk=self.kwargs["pk"])
            .select_related("league", "type")
            .first()
        )
        if config is None:
            raise Http404
        return config

    def item_url(self, name):
        """URL of the view ``name`` (``delete``, ``files``) of this document."""
        return reverse(
            f"documents:{name}",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.league.abbrev,
                "pk": self.config.pk,
            },
        )


class ItemSettingsView(DocumentScopedMixin, TemplateView):
    """One document of one league: settings, team-facing questions and rubric points."""

    template_name = "documents/editor.html"

    def get(self, request, *args, **kwargs):
        form = DocumentForm(instance=self.config, tournament=self.tournament)
        return render(request, self.template_name, self._context(form))

    def _save(self, request):
        """One save for the whole editor: settings, blocks and rubric together, or nothing."""
        form = DocumentForm(request.POST, instance=self.config, tournament=self.tournament)
        rubric = PostedRubric(request.POST)
        if form.is_valid() and not rubric.errors:
            with transaction.atomic():
                saved = form.save()
                sync_linked_files(saved)
                if rubric.present:
                    sync_review_blocks(saved, rubric.payload)
            messages.success(request, "Document saved.")
            return redirect(self.return_url())
        return render(request, self.template_name, self._context(form, rubric), status=400)

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "update_from_template":
            part = request.POST.get("part")
            if self.config.type_id is None or part not in PARTS:
                raise Http404
            updated_from_template(request, self.config, (part,))
            return self._redirect()
        return self._save(request)

    def return_url(self):
        """Where Save and Cancel go: the page the editor was opened from, else the hub."""
        hub = reverse("documents:hub", kwargs={"slug": self.tournament.slug})
        sport = self.request.GET.get("sport")
        return safe_next_url(self.request) or (f"{hub}?sport={sport}" if sport else hub)

    def _redirect(self):
        """Back to this editor (after "Update from template"), on the same tab, keeping ``next``."""
        url = settings_path(self.tournament, self.config)
        tab = editor_tab(self.request.GET.get("tab"))
        query = {"tab": tab} if tab != "general" else {}
        if next_url := safe_next_url(self.request):
            query["next"] = next_url
        return redirect(f"{url}?{urlencode(query)}" if query else url)

    def _context(self, form, rubric=None):
        config = self.config
        builder_blocks, raw_blocks_json = builder_seed(config.blocks, form, "blocks_json")
        tab = editor_tab(
            self.request.GET.get("tab"),
            form=form,
            blocks_field="blocks_json",
            rubric_errors=rubric.errors if rubric else (),
        )
        ctx = {
            "is_document": True,
            "base_template": TOURNAMENT_BASE,
            "editor_name": config.name,
            "heading": f"{config.name} \u00b7 {self.league.abbrev}",
            "blocks_field": "blocks_json",
            "blocks_auto_id": form["blocks_json"].auto_id,
            "next_url": safe_next_url(self.request),
            "cancel_url": self.return_url(),
            "tab": tab,
            "editor_tabs": document_tabs(config, self.tournament, tab),
            "tabs_label": "Document editor",
            "tournament": self.tournament,
            "league": self.league,
            "config": config,
            "form": form,
            "builder_blocks": builder_blocks,
            "read_only": self.tournament.is_archived,
            "raw_blocks_json": raw_blocks_json,
        }
        ctx.update(
            (rubric or PostedRubric({})).context(
                rubric_seed(ReviewBlock.objects.filter(document=config)),
                points_line(document_max_points(config)),
            )
        )
        slug = self.tournament.slug
        ctx.update(
            {
                "type_name": config.type.name if config.type_id else "",
                "update_parts": [(part, PART_NAMES[part]) for part in PARTS],
                "picker_url": self.item_url("files"),
                "hub_url": reverse("documents:hub", kwargs={"slug": slug})
                + f"?sport={self.league.league_type}",
                "teams_url": self.item_url("teams"),
                "import_teams_url": reverse("documents:import_teams", kwargs={"slug": slug}),
                "results_url": (
                    reverse("documents:results", kwargs={"slug": slug, "pk": config.pk})
                    if self.staff.everything and choice_questions(config)
                    else None
                ),
                "form_fields": [form[name] for name in DocumentForm.ORDER],
            }
        )
        return ctx


class ImportTeamsView(CapabilityRequiredMixin, TournamentScopedMixin, View):
    """GET: the tournament's teams as JSON for the "Import teams..." dialog of a choice question
    (P-M12): every team with its league, regions and organizations. The dialog filters them in
    the page."""

    required_caps = Cap.DOCS_CONFIGURE
    http_method_names = ["get"]

    def get(self, request, *args, **kwargs):
        leagues = list(
            leagues_for(request.user, self.tournament, Cap.DOCS_CONFIGURE).order_by("order", "name")
        )
        teams = Team.objects.filter(league__in=leagues).select_related("league")
        return JsonResponse(
            {
                "leagues": [
                    {
                        "abbrev": lg.abbrev,
                        "name": lg.name,
                        "soccer": lg.league_type == League.Type.SOCCER,
                    }
                    for lg in leagues
                ],
                "teams": [
                    {
                        "id": t.pk,
                        "name": t.name,
                        "league": t.league.abbrev,
                        "regions": list(t.regions or []),
                        "organizations": list(t.organizations or []),
                    }
                    for t in sorted(teams, key=lambda t: (t.league.order, t.league.name, t.name))
                ],
            }
        )


class ItemResultsView(CapabilityRequiredMixin, TournamentScopedMixin, TemplateView):
    """The Results tab of an item with a choice question (P-M12), for hosts only: the votes per
    option, and under them each team's vote with its other answers (the "Why?")."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    template_name = "documents/results.html"

    def _config(self):
        config = (
            Document.objects.filter(tournament=self.tournament, pk=self.kwargs["pk"])
            .select_related("league")
            .first()
        )
        if config is None or not choice_questions(config):
            raise Http404
        return config

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        config = self._config()
        reached = config.league.teams.count()
        documents = list(
            Submission.objects.filter(document=config, submitted_at__isnull=False)
            .select_related("team__league")
            .order_by("team__name")
        )
        questions = [
            q
            for block in config.blocks or []
            for q in block.get("questions") or []
            if q.get("type") not in ("explanationOnly",)
        ]
        tables = []
        for question in choice_questions(config):
            tally = {}
            for document in documents:
                for key in choice_keys(document.answers.get(question["question_id"])):
                    tally[key] = tally.get(key, 0) + 1
            labels = {o["key"]: o["label"] for o in question.get("options") or []}
            order = {o["key"]: i for i, o in enumerate(question.get("options") or [])}
            rows = sorted(
                (
                    {
                        "key": key,
                        "label": labels.get(key, "(an option that was removed)"),
                        "votes": n,
                    }
                    for key, n in tally.items()
                ),
                key=lambda r: (-r["votes"], order.get(r["key"], len(order)), r["label"]),
            )
            top = max((r["votes"] for r in rows), default=0)
            for row in rows:
                row["percent"] = round(100 * row["votes"] / top) if top else 0
            tables.append({"question": question, "rows": rows})
        votes = []
        for document in documents:
            answers = []
            for question in questions:
                value = document.answers.get(question["question_id"])
                if question["type"] == "choice":
                    value = ", ".join(choice_labels(question, value))
                elif question["type"] in DOCUMENT_FILE_QUESTION_TYPES:
                    continue
                if value in (None, "", []):
                    continue
                answers.append(
                    {
                        "title": question["title"],
                        "value": value,
                        "html": question["type"] == "input",
                    }
                )
            votes.append({"team": document.team, "answers": answers})
        ctx.update(
            {
                "tournament": self.tournament,
                "config": config,
                "tables": tables,
                "votes": votes,
                "voted": len(documents),
                "reached": reached,
                "back_url": settings_path(self.tournament, config),
            }
        )
        return ctx


class ItemFilesView(DocumentScopedMixin, View):
    """The Cabinet picker behind the description editor's "Attach file": GET lists the item's
    scope (this league's folder, Everyone, the sport's folder) as JSON; POST uploads a file into
    one of those folders and returns it, so a host never has to leave the item page."""

    def _folders(self):
        league = self.league
        can = Cap.TEAM_RESOURCES in self.staff.caps(league)
        return [
            ("league", f"{league.abbrev} folder", can),
            ("sport", f"All {League.Type(league.league_type).label} teams", can),
            ("everyone", "Everyone", self.staff.everything),
        ]

    @staticmethod
    def _in_folder(file, key):
        return {"league": bool(file.league_id), "sport": bool(file.sport)}.get(
            key, not file.league_id and not file.sport
        )

    def get(self, request, *args, **kwargs):
        files = list(scope_files(self.config).order_by("original_name"))
        return JsonResponse(
            {
                "folders": [
                    {
                        "key": key,
                        "label": label,
                        "can_upload": can and not self.tournament.is_archived,
                        "files": [
                            {"id": f.pk, "name": f.original_name, "size": f.size}
                            for f in files
                            if self._in_folder(f, key)
                        ],
                    }
                    for key, label, can in self._folders()
                ]
            }
        )

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self.config
        allowed = {key for key, _label, can in self._folders() if can}
        folder = request.POST.get("folder")
        if folder not in {key for key, _label, _can in self._folders()}:
            return JsonResponse({"error": "Name the folder to upload to."}, status=400)
        if folder not in allowed:
            return JsonResponse({"error": "You cannot upload to that folder."}, status=403)
        form = CabinetFileUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return JsonResponse({"error": " ".join(form.errors["file"])}, status=400)
        upload = form.cleaned_data["file"]
        row = CabinetFile.objects.create(
            tournament=self.tournament,
            league=config.league if folder == "league" else None,
            sport=config.league.league_type if folder == "sport" else "",
            file=upload,
            original_name=upload.name,
            content_type=upload.content_type or "",
            size=upload.size,
            uploaded_by=request.user,
        )
        return JsonResponse({"id": row.pk, "name": row.original_name, "size": row.size})


class ItemDeleteView(DocumentScopedMixin, TemplateView):
    """Delete an item from its hub row, after a red confirmation that names what goes
    with it: the teams' hand-ins and their versions, and the rubric and its reviews. "Off"
    keeps the row, so deleting is never the only way to hide an item."""

    template_name = "documents/delete.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        config = self.config
        documents = Submission.objects.filter(document=config)
        handed_in = documents.filter(submitted_at__isnull=False).count()
        ctx.update(
            {
                "tournament": self.tournament,
                "league": self.league,
                "config": config,
                "handed_in": handed_in,
                "versions": SubmissionVersion.objects.filter(submission__document=config).count(),
                "review_blocks": ReviewBlock.objects.filter(document=config).count(),
                "cancel_url": self.back_url(),
                "next_url": safe_next_url(self.request),
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self.config
        name = config.name
        config.delete()
        messages.success(request, f"Deleted {name} from {self.league.abbrev}.")
        return redirect(self.back_url())

    def back_url(self):
        """The page Delete was clicked on (the hub, with its sport view), else the hub."""
        return safe_next_url(self.request) or reverse(
            "documents:hub", kwargs={"slug": self.tournament.slug}
        )


class ItemResetView(DocumentScopedMixin, TemplateView):
    """ "Update from template": a red confirmation page that says what is replaced and what
    stays, then the POST, which runs the same ``update_from_template`` as the editor's dialog."""

    template_name = "documents/reset.html"

    def _config(self):
        if self.config.type_id is None:
            raise Http404
        return self.config

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        config = self._config()
        ctx.update(
            {
                "tournament": self.tournament,
                "league": self.league,
                "config": config,
                "type_name": config.type.name,
                "cancel_url": reverse("documents:hub", kwargs={"slug": self.tournament.slug}),
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self._config()
        updated_from_template(request, config)
        return redirect("documents:hub", slug=self.tournament.slug)
