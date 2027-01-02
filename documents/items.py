"""The pages of one document: settings, files, delete, reset and the team import."""

from copy import deepcopy
from urllib.parse import urlencode

from django.contrib import messages
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import TemplateView, View

from core.archive import ARCHIVED_MESSAGE, locks_tournament
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, TournamentScopedMixin
from core.models import League, Team
from core.roles import Cap
from core.scopes import leagues_for
from core.web.nav import safe_next_url
from documents.blocks import CABINET_LINK_RE
from documents.cabinet import FolderRules, league_scope
from documents.forms import CabinetFileUploadForm, DocumentForm, TeamDocumentForm, name_taken
from documents.models import CabinetFile, Document, ReviewBlock, Submission
from documents.rubric import PostedRubric, points_line, rubric_seed, sync_review_blocks
from documents.scoring import document_max_points, payload_max_points
from documents.tabs import TOURNAMENT_BASE, editor_context, editor_tab, save_editor, settings_path
from documents.types import PARTS, new_document, templates_for_league, update_from_template

#: What the editor says about updating one part of a document from its template: the question of
#: its dialog, the button and the message afterwards.
PART_TEXTS = {
    "general": (
        gettext_lazy("Update the general settings of %(name)s from %(template)s?"),
        gettext_lazy("Update general from template"),
        gettext_lazy("Updated the general settings of %(name)s from its template."),
    ),
    "blocks": (
        gettext_lazy("Update the blocks of %(name)s from %(template)s?"),
        gettext_lazy("Update blocks from template"),
        gettext_lazy("Updated the blocks of %(name)s from its template."),
    ),
    "rubric": (
        gettext_lazy("Update the rubric of %(name)s from %(template)s?"),
        gettext_lazy("Update rubric from template"),
        gettext_lazy("Updated the rubric of %(name)s from its template."),
    ),
}


def updated_from_template(request, config, parts=PARTS):
    """Run "Update from template" on ``parts`` of ``config`` (all, or one) and say so, with the
    reviewer assignments it removed. The editor's dialogs and the hub's confirmation page both
    end here."""
    removed = update_from_template(config, parts)
    if parts == PARTS:
        text = _("%(name)s was updated from its template.")
    else:
        (part,) = parts
        text = PART_TEXTS[part][2]
    text = text % {"name": config.name}
    if removed:
        gone = _("%(count)s reviewer assignment(s) of blocks that are gone were removed.")
        text += " " + gone % {"count": removed}
    messages.success(request, text)


def scope_files(config):
    """The Cabinet files an item can attach: its league's folder, the Everyone folder and its
    sport's folder."""
    return CabinetFile.objects.filter(
        league_scope(config.tournament_id, config.league_id, config.league.league_type)
    )


def sync_linked_files(config):
    """Rebuild ``config.linked_files`` from the Cabinet links in its description. Only files of
    the item's scope count; anything else in the text stays a dead link."""
    wanted = {int(pk) for pk in CABINET_LINK_RE.findall(config.description or "")}
    config.linked_files.set(scope_files(config).filter(pk__in=wanted))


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

    def after_form(self, saved):
        """Runs once the settings are saved, before a posted rubric is stored."""
        sync_linked_files(saved)

    def _save(self, request):
        """One save for the whole editor: settings, blocks and rubric together, or nothing."""
        form = DocumentForm(request.POST, instance=self.config, tournament=self.tournament)
        rubric = PostedRubric(request.POST)
        if save_editor(form, rubric, sync_review_blocks, after_form=self.after_form):
            messages.success(request, self.saved_message(form.instance))
            return redirect(self.return_url())
        return render(
            request, self.template_name, self._context(form, rubric), status=form.invalid_status
        )

    def saved_message(self, config):
        return _("Document saved.")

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
        slug = self.tournament.slug
        saved = config.pk is not None
        type_name = config.type.name if saved and config.type_id else ""
        # An unsaved document (Add document) starts from its template's rubric, if any.
        seed = (
            rubric_seed(ReviewBlock.objects.filter(document=config))
            if saved
            else deepcopy(config.type.rubric if config.type_id else [])
        )
        return editor_context(
            self.request,
            form=form,
            rubric=rubric,
            saved_blocks=config.blocks,
            rubric_seed=seed,
            points=points_line(document_max_points(config) if saved else payload_max_points(seed)),
            name=config.name,
            heading=f"{config.name} \u00b7 {self.league.abbrev}",
            tabs_url=self.tabs_url(),
            tabs_label=_("Document editor"),
            cancel_url=self.return_url(),
            is_document=True,
            base_template=TOURNAMENT_BASE,
            tournament=self.tournament,
            league=self.league,
            config=config,
            read_only=self.tournament.is_archived,
            type_name=type_name,
            update_parts=[
                (part, question % {"name": config.name, "template": type_name}, action)
                for part, (question, action, _done) in PART_TEXTS.items()
            ],
            picker_url=self.item_url("files") if saved else self.url("documents:add_files"),
            hub_url=reverse("documents:hub", kwargs={"slug": slug})
            + f"?sport={self.league.league_type}",
            teams_url=self.item_url("teams") if saved else "",
            import_teams_url=reverse("documents:import_teams", kwargs={"slug": slug}),
        )

    def tabs_url(self) -> str:
        """The page the General/Blocks/Rubric tab links point at."""
        return settings_path(self.tournament, self.config)


class DocumentAddView(ItemSettingsView):
    """ "Add document" on a league's hub card: the editor of a new document of the URL's league,
    a copy of ``?type=`` (a template the league is offered; named after it unless ``?name=``) or
    an empty one called ``?name=``. Nothing is stored until Save, which also copies the
    template's rubric; Cancel leaves nothing behind. A name the league has (any case) is refused
    here and on Save (``DocumentForm.clean_name``)."""

    @cached_property
    def config(self):
        raw = self.request.GET.get("type") or ""
        doc_type = templates_for_league(self.league).filter(pk=parse_pk(raw) or 0).first()
        if raw and doc_type is None:
            if self.request.method != "POST":
                raise Http404  # a template that is not on offer
            # Deleted while the form was open: Save shows an error and keeps what was typed.
            self.template_gone = True
            name = self.request.POST.get("name") or "Document"  # not translated
            return new_document(self.league, None, name)
        return new_document(self.league, doc_type, self.chosen_name() or None)

    template_gone = False

    def tabs_url(self) -> str:
        """This page with its query (type, name, next) but no ``tab``, for the tab links."""
        query = {k: v for k, v in self.request.GET.items() if k != "tab"}
        return f"{self.request.path}?{urlencode(query)}"

    def chosen_name(self) -> str:
        return " ".join((self.request.GET.get("name") or "").split())

    def return_url(self):
        hub = reverse("documents:hub", kwargs={"slug": self.tournament.slug})
        return safe_next_url(self.request) or f"{hub}#league-{self.league.pk}"

    def _refuse_unnamed(self, request):
        """An empty document needs ``?name=`` (its default questions are titled after it): back
        to the hub card, saying so; None when there is a name or a template."""
        if self.config.type_id is None and not self.chosen_name():
            messages.error(request, _("Give the new document a name."))
            return redirect(self.return_url())
        return None

    def get(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            messages.error(request, ARCHIVED_MESSAGE)
            return redirect(self.return_url())
        if refused := self._refuse_unnamed(request):
            return refused
        name = self.chosen_name()
        if name and name_taken(self.league, name):
            messages.error(
                request,
                _("%(league)s already has a document called %(name)s.")
                % {"league": self.league.abbrev, "name": name},
            )
            return redirect(self.return_url())
        return super().get(request, *args, **kwargs)

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if self.config and self.template_gone:
            form = DocumentForm(request.POST, instance=self.config, tournament=self.tournament)
            form.is_valid()
            form.add_error(None, _("The template was deleted; choose another or start empty."))
            context = self._context(form, PostedRubric(request.POST))
            return render(request, self.template_name, context, status=400)
        return self._refuse_unnamed(request) or self._save(request)

    def after_form(self, saved):
        super().after_form(saved)
        # The template's rubric even when the page posted none (without the builder's script).
        if saved.type_id and saved.type.rubric:
            sync_review_blocks(saved, deepcopy(saved.type.rubric))

    def saved_message(self, config):
        return _("Added %(name)s to %(league)s.") % {
            "name": config.name,
            "league": self.league.abbrev,
        }


class DocumentTeamsView(DocumentScopedMixin, TemplateView):
    """Every team of a league with its hand-in state for one document (enabled, public,
    deadline, penalty), each row a single-row-edit form: the row to update is the ``team_pk``
    POST field on this same URL (mirrors ``CabinetFolderView``'s delete-vs-upload
    discrimination).

    Searchable by team name entirely client-side (``static/js/team_access_filter.js``,
    live on every keystroke, no server round-trip): the view always renders every team, and
    ``?q=...`` only seeds the search box (a deep link, and the no-JS fallback)."""

    template_name = "documents/teams.html"

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    @locks_tournament
    def post(self, request, *args, **kwargs):
        team_pk = parse_pk(request.POST.get("team_pk"))
        if team_pk is None:
            raise Http404
        team = get_object_or_404(Team, pk=team_pk, league=self.league)
        # An unsaved stand-in until the form is valid: a rejected post creates no row.
        document = Submission.objects.filter(team=team, document=self.config).first() or Submission(
            team=team, document=self.config
        )
        form = self._row_form(team, document, data=request.POST)
        if form.is_valid():
            form.save()
            messages.success(
                request, _("Updated document access for %(team)s.") % {"team": team.name}
            )
            return redirect(self._list_url())
        # Every row has the same fields, so name the team in the summary
        # links. Relabel the cached bound fields: is_valid() already built them.
        for bound_field in form:
            bound_field.label = f"{team.name} \u00b7 {bound_field.label}"
        return render(
            request,
            self.template_name,
            self._context(error_team_pk=team.pk, error_form=form),
            status=form.invalid_status,
        )

    def _list_url(self):
        url = self.item_url("teams")
        query = self.request.GET.urlencode()
        return f"{url}?{query}" if query else url

    def _row_form(self, team, document, data=None):
        # One form per row on a single page: per-row ids keep them unique
        # and let the "Not saved" summary link to the failing row's input.
        form = TeamDocumentForm(
            data, instance=document, tournament=self.tournament, auto_id=f"id_team{team.pk}_%s"
        )
        # HTML5 form="..." attribute lets each row's inputs live inside the
        # <table> while submitting to a same-named empty <form> placed
        # outside it -- valid markup for "one form per table row" without
        # nesting <form> inside <tr>. See teams.html.
        form_id = f"doc-row-{team.pk}"
        for field in form.fields.values():
            field.widget.attrs["form"] = form_id
        return form

    def _context(self, error_team_pk=None, error_form=None):
        documents_by_team = {d.team_id: d for d in Submission.objects.filter(document=self.config)}
        rows = []
        for team in self.league.teams.order_by("name"):
            document = documents_by_team.get(team.pk)
            if error_team_pk == team.pk:
                form = error_form
            else:
                form = self._row_form(team, document or Submission())
            rows.append({"team": team, "document": document, "form": form})
        return {
            "tournament": self.tournament,
            "league": self.league,
            "config": self.config,
            "error_form": error_form,
            "q": (self.request.GET.get("q") or "").strip(),
            "rows": rows,
            "settings_url": settings_path(self.tournament, self.config),
        }


class ImportTeamsView(CapabilityRequiredMixin, TournamentScopedMixin, View):
    """GET: the tournament's teams as JSON for the "Import teams..." dialog of a choice question
    : every team with its league, regions and organizations. The dialog filters them in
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


class ItemFilesView(FolderRules, DocumentScopedMixin, View):
    """The Cabinet picker behind the description editor's "Attach file": GET lists the item's
    scope (this league's folder, Everyone, the sport's folder) as JSON; POST uploads a file into
    one of those folders and returns it, so a host never has to leave the item page."""

    def _folders(self):
        league = self.league
        return [
            (
                "league",
                _("%(league)s folder") % {"league": league.abbrev},
                self.can_use_league(league),
            ),
            (
                "sport",
                _("All %(sport)s teams") % {"sport": League.Type(league.league_type).label},
                self.can_use_sport(league.league_type),
            ),
            ("everyone", _("Everyone"), self.can_use_everyone()),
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
            return JsonResponse({"error": _("Name the folder to upload to.")}, status=400)
        if folder not in allowed:
            return JsonResponse({"error": _("You cannot upload to that folder.")}, status=403)
        form = CabinetFileUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return JsonResponse({"error": " ".join(form.errors["file"])}, status=400)
        upload = form.cleaned_data["file"]
        row = CabinetFile.from_upload(
            upload,
            request.user,
            tournament=self.tournament,
            league=config.league if folder == "league" else None,
            sport=config.league.league_type if folder == "sport" else "",
        )
        return JsonResponse({"id": row.pk, "name": row.original_name, "size": row.size})


class DocumentAddFilesView(ItemFilesView):
    """The Cabinet picker of the Add document editor: the scope of the URL's league."""

    @cached_property
    def config(self):
        return Document(league=self.league, tournament=self.tournament)


class ItemDeleteView(DocumentScopedMixin, View):
    """Delete an item from its hub row. The row's button asks first in the shared pop-up
    (confirm_forms.js), naming what goes with it: the teams' hand-ins and their versions, and
    the rubric and its reviews. "Off" keeps the row, so deleting is never the only way to hide
    an item."""

    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self.config
        name = config.name
        config.delete()
        messages.success(
            request,
            _("Deleted %(name)s from %(league)s.") % {"name": name, "league": self.league.abbrev},
        )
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
