"""The pages of one document: settings, files, delete, reset, results and the team import."""

import json
from copy import deepcopy

from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.http import Http404, JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core import wizard
from core.archive import locks_tournament
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, TournamentScopedMixin
from core.models import League, Team
from core.roles import Cap, Sport
from documents.forms import CabinetFileUploadForm, DocumentForm
from documents.models import (
    DOCUMENT_FILE_QUESTION_TYPES,
    CabinetFile,
    Document,
    ReviewAssignment,
    ReviewBlock,
    Submission,
    SubmissionVersion,
)
from documents.review import (
    PostedRubric,
    document_max_points,
    points_line,
    rubric_seed,
    sync_review_blocks,
)
from documents.scope import leagues_for, wide_sports
from documents.submissions import submission_rows
from documents.submit import CABINET_LINK_RE, builder_can_load, choice_keys, choice_labels
from documents.tabs import document_tabs, editor_tab
from documents.types import TYPE_FIELDS, link_shared, reset_to_type, type_differences


def scope_files(config):
    """The Cabinet files an item can attach: its league's folder, the Everyone folder and its
    sport's folder (the item's scope, P-M5)."""
    sport = config.league.league_type if config.league_id else config.sport
    scope = Q(league=None, team=None, sport="")
    if config.league_id:
        scope |= Q(league_id=config.league_id)
    if sport:
        scope |= Q(league=None, team=None, sport=sport)
    return CabinetFile.objects.filter(tournament_id=config.tournament_id).filter(scope)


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


class ItemScopeMixin:
    """Lets an item view serve the league URL (``leagues/<abbrev>/documents/<pk>/...``) and the
    league-less one (``documents/<pk>/...``) of an item for everyone or for all soccer
    teams (P-M3). ``self.league`` is ``None`` on the second; list this mixin before the league
    mixins."""

    capability_sport = Sport.SOCCER

    @cached_property
    def league(self):
        if "abbrev" not in self.kwargs:
            return None
        return super().league

    def url_kwargs(self) -> dict:
        if self.league is None:
            return TournamentScopedMixin.url_kwargs(self)
        return super().url_kwargs()

    def scope_context(self) -> dict:
        if self.league is None:
            return TournamentScopedMixin.scope_context(self)
        return super().scope_context()

    def item_or_404(self):
        """The hand-in item of the URL: a row of the URL's league, or a league-less row of
        this tournament that reaches soccer teams."""
        if self.league is None:
            config = Document.objects.filter(
                tournament=self.tournament,
                league__isnull=True,
                sport__in=wide_sports(self.staff),
                pk=self.kwargs["pk"],
            ).first()
        else:
            config = Document.objects.filter(league=self.league, pk=self.kwargs["pk"]).first()
        if config is None:
            raise Http404
        return config

    def item_url(self, name, config=None, **extra):
        """URL of the view ``name`` (``settings``, ``delete``, ``files``) for the item in its
        scope as it is now."""
        config = config or self.item_or_404()
        if config.league_id:
            return reverse(
                f"documents:{name}",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": config.league.abbrev,
                    "pk": config.pk,
                    **extra,
                },
            )
        return reverse(
            f"documents:{name}_wide",
            kwargs={"slug": self.tournament.slug, "pk": config.pk, **extra},
        )


class ItemSettingsView(ItemScopeMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """One document of one league (or for everyone): settings, team-facing questions and rubric
    points."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "documents/settings.html"

    def _config(self):
        config = self.item_or_404()
        return config.league, config

    def get(self, request, *args, **kwargs):
        league, config = self._config()
        form = DocumentForm(instance=config, tournament=self.tournament)
        return render(request, self.template_name, self._context(league, config, form))

    def _save(self, request):
        """One save for the whole editor: settings, blocks and rubric together, or nothing."""
        league, config = self._config()
        form = DocumentForm(request.POST, instance=config, tournament=self.tournament)
        rubric = PostedRubric(request.POST if league is not None else {})
        if form.is_valid() and not rubric.errors:
            with transaction.atomic():
                saved = form.save()
                sync_linked_files(saved)
                if form.cleaned_data.get("scope") == "together":
                    link_shared(saved)
                if rubric.present:
                    sync_review_blocks(league, rubric.payload, config=saved)
            messages.success(request, "Document saved.")
            return self._redirect(league)
        return render(
            request, self.template_name, self._context(league, config, form, rubric), status=400
        )

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "load_type_rubric":
            league, config = self._config()
            if config.type is None or not config.type.rubric:
                raise Http404
            with transaction.atomic():
                dropped = ReviewAssignment.objects.filter(review_block__document=config).count()
                sync_review_blocks(league, deepcopy(config.type.rubric), config=config)
                kept = ReviewAssignment.objects.filter(review_block__document=config).count()
            messages.success(
                request,
                "The rubric of the template was loaded. Your scoring settings stay."
                + (
                    f" {dropped - kept} reviewer assignment(s) of blocks that are gone were removed."
                    if dropped > kept
                    else ""
                ),
            )
            return self._redirect(league, stay=True)
        return self._save(request)

    def _redirect(self, league, *, stay=False):
        # In the wizard's hand-in step a saved material goes back to the team materials list,
        # where the other materials are set up (N81). Loading the rubric stays on the page.
        if not stay and wizard.on_step(self.request, self.tournament, "handin"):
            return redirect("documents:hub", slug=self.tournament.slug)
        # The scope may just have changed, so the URL follows the row as it is saved now.
        config = Document.objects.filter(pk=self.kwargs["pk"]).first() or self.item_or_404()
        url = self.item_url("settings", config)
        tab = editor_tab(self.request.GET.get("tab"), has_rubric=config.league_id is not None)
        return redirect(url if tab == "general" else f"{url}?tab={tab}")

    def _context(self, league, config, form, rubric=None):
        builder_blocks, raw_blocks_json = builder_seed(config.blocks, form, "blocks_json")
        sport = league.league_type if league is not None else ""
        tab = editor_tab(
            self.request.GET.get("tab"),
            has_rubric=league is not None,
            form=form,
            blocks_field="blocks_json",
            rubric_errors=rubric.errors if rubric else (),
        )
        ctx = {
            "tab": tab,
            "tabs": document_tabs(config, self.tournament, tab),
            "tabs_label": "Document editor",
            "tournament": self.tournament,
            "league": league,
            "config": config,
            "form": form,
            "builder_blocks": builder_blocks,
            "read_only": self.tournament.is_archived,
            "raw_blocks_json": raw_blocks_json,
        }
        if league is not None:
            ctx.update(
                (rubric or PostedRubric({})).context(
                    rubric_seed(ReviewBlock.objects.filter(document=config)),
                    points_line(document_max_points(config)),
                )
            )
        pk = config.pk
        ctx.update(
            {
                "has_type_rubric": bool(config.type_id and config.type.rubric),
                "type_name": config.type.name if config.type_id else "",
                "picker_url": self.item_url("files", config),
                "delete_url": self.item_url("delete", config),
                "hub_url": reverse("documents:hub", kwargs={"slug": self.tournament.slug})
                + (f"?sport={sport}" if sport else ""),
                "teams_url": reverse(
                    "documents:teams",
                    kwargs={"slug": self.tournament.slug, "abbrev": league.abbrev, "pk": pk},
                )
                if league is not None
                else None,
                "scope_label": config.scope_label,
                "import_teams_url": reverse(
                    "documents:import_teams", kwargs={"slug": self.tournament.slug}
                ),
                "results_url": (
                    reverse("documents:results", kwargs={"slug": self.tournament.slug, "pk": pk})
                    if self.staff.everything and choice_questions(config)
                    else None
                ),
                "form_fields": [form[name] for name in DocumentForm.ORDER],
            }
        )
        return ctx


def choice_questions(config) -> list[dict]:
    """The ``choice`` questions of ``config``'s form, in order. Blocks the builder cannot read
    (a ``null`` entry an older save left) are skipped."""
    return [
        q
        for block in config.blocks or []
        if isinstance(block, dict) and isinstance(block.get("questions"), list)
        for q in block["questions"]
        if isinstance(q, dict) and q.get("type") == "choice"
    ]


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
        reached = {
            row.team.pk for row in submission_rows(self.tournament) if row.config.pk == config.pk
        }
        documents = list(
            Submission.objects.filter(document=config, submitted_at__isnull=False)
            .select_related("portal__team__league")
            .order_by("portal__team__name")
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
            votes.append({"team": document.portal.team, "answers": answers})
        ctx.update(
            {
                "tournament": self.tournament,
                "config": config,
                "tables": tables,
                "votes": votes,
                "voted": len(documents),
                "reached": len(reached),
                "back_url": (
                    reverse(
                        "documents:settings",
                        kwargs={
                            "slug": self.tournament.slug,
                            "abbrev": config.league.abbrev,
                            "pk": config.pk,
                        },
                    )
                    if config.league_id
                    else reverse(
                        "documents:settings_wide",
                        kwargs={"slug": self.tournament.slug, "pk": config.pk},
                    )
                ),
            }
        )
        return ctx


class ItemFilesView(ItemScopeMixin, CapabilityRequiredMixin, LeagueScopedMixin, View):
    """The Cabinet picker behind the description editor's "Attach file": GET lists the item's
    scope (this league's folder, Everyone, the sport's folder) as JSON; POST uploads a file into
    one of those folders and returns it, so a host never has to leave the item page."""

    required_caps = Cap.DOCS_CONFIGURE

    def _config(self):
        return self.item_or_404()

    def _folders(self, config):
        league = config.league
        caps = self.staff.caps(league, self.capability_sport)
        can = Cap.TEAM_RESOURCES in caps
        folders = []
        if league is not None:
            folders.append(("league", f"{league.abbrev} folder", can))
        sport = league.league_type if league is not None else config.sport
        if sport:
            folders.append(("sport", f"All {League.Type(sport).label} teams", can))
        folders.append(("everyone", "Everyone", self.staff.everything))
        return folders

    @staticmethod
    def _in_folder(file, key):
        return {"league": bool(file.league_id), "sport": bool(file.sport)}.get(
            key, not file.league_id and not file.sport
        )

    def get(self, request, *args, **kwargs):
        config = self._config()
        files = list(scope_files(config).order_by("original_name"))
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
                    for key, label, can in self._folders(config)
                ]
            }
        )

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self._config()
        allowed = {key for key, _label, can in self._folders(config) if can}
        folder = request.POST.get("folder")
        if folder not in {key for key, _label, _can in self._folders(config)}:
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
            sport=(config.league.league_type if config.league_id else config.sport)
            if folder == "sport"
            else "",
            file=upload,
            original_name=upload.name,
            content_type=upload.content_type or "",
            size=upload.size,
            uploaded_by=request.user,
        )
        return JsonResponse({"id": row.pk, "name": row.original_name, "size": row.size})


class ItemDeleteView(ItemScopeMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """Delete an item from its settings page, after a red confirmation that names what goes
    with it: the teams' hand-ins and their versions, and the rubric and its reviews. "Off"
    keeps the row, so deleting is never the only way to hide an item."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "documents/delete.html"

    def _config(self):
        return self.item_or_404()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        config = self._config()
        documents = Submission.objects.filter(document=config)
        handed_in = documents.filter(submitted_at__isnull=False).count()
        ctx.update(
            {
                "tournament": self.tournament,
                "league": self.league,
                "scope_label": config.scope_label,
                "config": config,
                "handed_in": handed_in,
                "versions": SubmissionVersion.objects.filter(submission__document=config).count(),
                "review_blocks": ReviewBlock.objects.filter(document=config).count(),
                "cancel_url": self.item_url("settings", config),
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self._config()
        name = config.name
        config.delete()
        messages.success(request, f"Deleted {name} from {config.scope_label}.")
        return redirect("documents:hub", slug=self.tournament.slug)


class ItemResetView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """ "Update from template": a red confirmation page naming each field of the document that is
    replaced by its template's current state, then the POST (P-M1'). Only template-governed fields
    change."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "documents/reset.html"

    def _config(self):
        config = Document.objects.filter(league=self.league, pk=self.kwargs["pk"]).first()
        if config is None or config.type_id is None:
            raise Http404
        return config

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        config = self._config()
        ctx.update(
            {
                "tournament": self.tournament,
                "league": self.league,
                "config": config,
                "fields": [TYPE_FIELDS[k] for k in type_differences(config)],
                "type_name": config.type.name,
                "cancel_url": reverse("documents:hub", kwargs={"slug": self.tournament.slug}),
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self._config()
        changed = reset_to_type(config)
        if changed:
            messages.success(
                request, f"{config.name} updated from its template: {', '.join(changed).lower()}."
            )
        else:
            messages.info(request, f"{config.name} already matches its template.")
        return redirect("documents:hub", slug=self.tournament.slug)
