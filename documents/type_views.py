"""The document type library pages: the site library (superuser) and a tournament's types
(hosts). Editing a type never touches a document."""

import json

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.generic import TemplateView

from core.archive import locks_tournament
from core.shorturl import SiteAdminRequiredMixin
from documents.forms import DocumentTypeForm
from documents.hub import DocumentsTabMixin
from documents.items import builder_seed
from documents.models import Document, DocumentType
from documents.review import apply_points, points_context, validate_review_blocks_payload
from documents.submit import builder_can_load
from documents.tabs import type_tabs
from documents.types import copy_to_tournament, default_blocks

SITE_BASE = "base.html"
TOURNAMENT_BASE = "tournament/_base_tournament.html"


class _TypePages:
    """List and edit pages shared by the site library and a tournament's types. ``tournament``
    is None for the site library."""

    list_name = ""
    edit_name = ""

    def scope_tournament(self):
        return None

    def type_route_kwargs(self, **extra):
        tournament = self.scope_tournament()
        return {**({"slug": tournament.slug} if tournament else {}), **extra}

    def types(self):
        return DocumentType.objects.filter(tournament=self.scope_tournament())

    def library(self):
        return DocumentType.objects.filter(tournament__isnull=True)

    def form_sports(self):
        """The sports the caller may file a type under; None means every sport."""
        return None

    def get_type(self):
        chosen = self.types().filter(pk=self.kwargs["pk"]).first()
        if chosen is None:
            raise Http404
        return chosen

    def page(self, request, template, context, status=200):
        tournament = self.scope_tournament()
        context = {
            "base_template": TOURNAMENT_BASE if tournament else SITE_BASE,
            "type_scope": tournament,
            "list_url": reverse(self.list_name, kwargs=self.type_route_kwargs()),
            **context,
        }
        if tournament:
            context.update(self.tab_context())
        return render(request, template, context, status=status)

    def edit_url(self, doc_type):
        return reverse(self.edit_name, kwargs=self.type_route_kwargs(pk=doc_type.pk))


class _ListPage(_TypePages):
    def list_context(self):
        return {}

    def get(self, request, *args, **kwargs):
        return self.page(
            request,
            "documents/types.html",
            {
                "types": [(t, self.edit_url(t)) for t in self.types()],
                "edit_name": self.edit_name,
                **self.list_context(),
            },
        )

    def create(self, request):
        name = (request.POST.get("name") or "").strip()
        if not name:
            messages.error(request, "Give the new template a name.")
            return redirect(self.list_url())
        created = DocumentType.objects.create(
            tournament=self.scope_tournament(),
            name=name,
            hand_in=Document.HandIn.FORM,
            blocks=default_blocks(Document.HandIn.FORM, name),
        )
        messages.success(request, f"Added the template {created.name}.")
        return redirect(self.edit_url(created))

    def list_url(self):
        return reverse(self.list_name, kwargs=self.type_route_kwargs())


class _EditPage(_TypePages):
    rubric_name = ""
    #: The settings page's fields, in its order; the deadline date and the league scope make no
    #: sense for a template and are left out. The block builder follows them.
    FIELDS = (
        "name",
        "description",
        "hand_in",
        "formats",
        "max_file_mb",
        "requirement",
        "deadline_zone",
        "late_policy",
        "late_penalty_percent",
        "unscored",
        "counts_toward_ranking",
        "score_mode",
        "sport",
        "year",
    )

    def edit_page(self, request, chosen, form, status=200):
        blocks, raw = builder_seed(chosen.blocks, form, "blocks")
        tab = "blocks" if request.GET.get("tab") == "blocks" else "general"
        rubric_url = reverse(self.rubric_name, kwargs=self.type_route_kwargs(pk=chosen.pk))
        return self.page(
            request,
            "documents/type_form.html",
            {
                "doc_type": chosen,
                "form": form,
                "tab": tab,
                "editor_tabs": type_tabs(self.edit_url(chosen), rubric_url, tab),
                "form_fields": [form[name] for name in self.FIELDS],
                "builder_blocks": blocks,
                "raw_blocks_json": raw,
            },
            status=status,
        )

    def get(self, request, *args, **kwargs):
        chosen = self.get_type()
        return self.edit_page(
            request, chosen, DocumentTypeForm(instance=chosen, sports=self.form_sports())
        )

    def save(self, request):
        chosen = self.get_type()
        if request.POST.get("action") == "delete":
            chosen.delete()  # documents made from it keep their settings (SET_NULL)
            messages.success(request, f"Deleted the template {chosen.name}.")
            return redirect(reverse(self.list_name, kwargs=self.type_route_kwargs()))
        form = DocumentTypeForm(request.POST, instance=chosen, sports=self.form_sports())
        if form.is_valid():
            form.save()
            messages.success(request, "Template saved.")
            return redirect(reverse(self.list_name, kwargs=self.type_route_kwargs()))
        return self.edit_page(request, chosen, form, status=400)


class _RubricPage(_TypePages):
    """The template's rubric: the league document's review-config builder, stored in
    ``DocumentType.rubric`` instead of review blocks."""

    rubric_name = ""

    def rubric_page(self, request, chosen, *, seed, errors=(), raw=None, status=200, points=None):
        return self.page(
            request,
            "documents/type_rubric.html",
            {
                "doc_type": chosen,
                "seed": seed,
                "errors": list(errors),
                "raw_blocks_json": raw,
                "edit_url": self.edit_url(chosen),
                "points": points or points_context(chosen.scoring),
                "editor_tabs": type_tabs(
                    self.edit_url(chosen),
                    reverse(self.rubric_name, kwargs=self.type_route_kwargs(pk=chosen.pk)),
                    "rubric",
                ),
            },
            status=status,
        )

    def get(self, request, *args, **kwargs):
        chosen = self.get_type()
        return self.rubric_page(request, chosen, seed=chosen.rubric)

    def save_rubric(self, request):
        chosen = self.get_type()
        raw = request.POST.get("blocks_json") or ""
        if not raw.strip():
            return self.rubric_page(
                request,
                chosen,
                seed=chosen.rubric,
                errors=[
                    "Nothing was sent for the rubric, so nothing was changed. Reload the page."
                ],
                status=400,
            )
        try:
            payload = json.loads(raw)
            errors = validate_review_blocks_payload(payload)
        except json.JSONDecodeError as exc:
            payload, errors = None, [f"Invalid JSON: {exc}"]
        scoring, point_errors = apply_points(request.POST, chosen.scoring)
        errors = [*errors, *point_errors]
        if errors:
            from_builder = request.POST.get("blocks_editor") != "json" and builder_can_load(payload)
            return self.rubric_page(
                request,
                chosen,
                seed=payload if from_builder else chosen.rubric,
                errors=errors,
                raw=None if from_builder else raw,
                status=400,
            )
        chosen.rubric, chosen.scoring = payload, scoring
        chosen.save(update_fields=["rubric", "scoring"])
        messages.success(request, "Rubric saved.")
        return redirect(reverse(self.rubric_name, kwargs=self.type_route_kwargs(pk=chosen.pk)))


class SiteTypesView(SiteAdminRequiredMixin, _ListPage, TemplateView):
    """The site library: the types every tournament can copy. Superusers only."""

    list_name = "documents:types"
    edit_name = "documents:type_edit"

    def post(self, request, *args, **kwargs):
        return self.create(request)


class SiteTypeEditView(SiteAdminRequiredMixin, _EditPage, TemplateView):
    list_name = "documents:types"
    edit_name = "documents:type_edit"
    rubric_name = "documents:type_rubric"

    def post(self, request, *args, **kwargs):
        return self.save(request)


class SiteTypeRubricView(SiteAdminRequiredMixin, _RubricPage, TemplateView):
    list_name = "documents:types"
    edit_name = "documents:type_edit"
    rubric_name = "documents:type_rubric"

    def post(self, request, *args, **kwargs):
        return self.save_rubric(request)


class _TournamentPage(DocumentsTabMixin):
    active_tab = "types"

    def scope_tournament(self):
        return self.tournament

    def form_sports(self):
        if self.staff.everything:
            return None
        return {lg.league_type for lg in self.leagues(all_sports=True)}

    def _sport_filter(self, qs):
        """Hosts see every type; anyone else only the types of no sport or of a sport they
        hold DOCS_CONFIGURE in."""
        sports = self.form_sports()
        return qs if sports is None else qs.filter(sport__in=["", *sports])

    def types(self):
        return self._sport_filter(super().types())

    def library(self):
        return self._sport_filter(super().library())

    def tab_context(self):
        return super().get_context_data()


class TournamentTypesView(_TournamentPage, _ListPage, TemplateView):
    """The tournament's own types, and "Copy from library"."""

    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"

    def list_context(self):
        copied = set(self.types().values_list("source_id", flat=True))
        return {
            "library": [(t, t.pk in copied) for t in self.library()],
            "archived": self.tournament.is_archived,
        }

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if request.POST.get("action") != "copy":
            return self.create(request)
        wanted = [pk for pk in request.POST.getlist("types") if pk.isdigit()]
        site_types = list(self.library().filter(pk__in=wanted))
        if not site_types:
            messages.error(request, "Tick at least one template to copy.")
        else:
            copies = copy_to_tournament(site_types, self.tournament)
            messages.success(request, f"Copied {len(copies)} template(s) from the library.")
        return redirect(self.list_url())


class TournamentTypeEditView(_TournamentPage, _EditPage, TemplateView):
    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"

    @locks_tournament
    def post(self, request, *args, **kwargs):
        return self.save(request)

    rubric_name = "documents:tournament_type_rubric"


class TournamentTypeRubricView(_TournamentPage, _RubricPage, TemplateView):
    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"
    rubric_name = "documents:tournament_type_rubric"

    @locks_tournament
    def post(self, request, *args, **kwargs):
        return self.save_rubric(request)
