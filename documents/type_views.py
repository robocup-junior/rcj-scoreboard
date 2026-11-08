"""The document type library pages: the site library (superuser) and a tournament's types
(hosts). Editing a type never touches a copy or a document; copying and "Update from library"
are the only ways a library template reaches a tournament."""

from django.contrib import messages
from django.db import transaction
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.archive import locks_tournament
from core.shorturl import SiteAdminRequiredMixin
from documents.forms import DocumentTypeForm
from documents.hub import DocumentsTabMixin
from documents.items import builder_seed
from documents.library import (
    MAX_BYTES,
    LibraryFileError,
    export_json,
    import_bundled,
    import_library,
)
from documents.models import Document, DocumentType
from documents.review import PostedRubric, payload_max_points, points_line
from documents.tabs import editor_tab, editor_tabs
from documents.types import copy_to_tournament, default_blocks, update_from_library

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

    def edit_page(self, request, chosen, form, status=200, rubric=None):
        blocks, raw = builder_seed(chosen.blocks, form, "blocks")
        rubric = rubric or PostedRubric({})
        tab = editor_tab(
            request.GET.get("tab"),
            has_rubric=True,
            form=form,
            blocks_field="blocks",
            rubric_errors=rubric.errors,
        )
        return self.page(
            request,
            "documents/type_form.html",
            {
                "doc_type": chosen,
                "form": form,
                "tab": tab,
                "editor_tabs": editor_tabs(self.edit_url(chosen), tab),
                "form_fields": [form[name] for name in self.FIELDS],
                "builder_blocks": blocks,
                "update_url": reverse(
                    "documents:tournament_type_update",
                    kwargs=self.type_route_kwargs(pk=chosen.pk),
                )
                if self.scope_tournament() and chosen.source_id
                else "",
                "raw_blocks_json": raw,
                **rubric.context(chosen.rubric, points_line(payload_max_points(chosen.rubric))),
            },
            status=status,
        )

    def get(self, request, *args, **kwargs):
        chosen = self.get_type()
        return self.edit_page(
            request, chosen, DocumentTypeForm(instance=chosen, sports=self.form_sports())
        )

    def save(self, request):
        """One save for the whole editor: settings, blocks and rubric together, or nothing."""
        chosen = self.get_type()
        if request.POST.get("action") == "delete":
            chosen.delete()  # documents made from it keep their settings (SET_NULL)
            messages.success(request, f"Deleted the template {chosen.name}.")
            return redirect(reverse(self.list_name, kwargs=self.type_route_kwargs()))
        form = DocumentTypeForm(request.POST, instance=chosen, sports=self.form_sports())
        rubric = PostedRubric(request.POST)
        if form.is_valid() and not rubric.errors:
            with transaction.atomic():
                saved = form.save()
                if rubric.present:
                    saved.rubric = rubric.payload
                    saved.save(update_fields=["rubric"])
            messages.success(request, "Template saved.")
            return redirect(reverse(self.list_name, kwargs=self.type_route_kwargs()))
        return self.edit_page(request, chosen, form, status=400, rubric=rubric)


class _RubricPage(_TypePages):
    """The rubric is the Rubric tab of the edit page; the old URL goes there."""

    def get(self, request, *args, **kwargs):
        return redirect(f"{self.edit_url(self.get_type())}?tab=rubric")


class SiteTypesView(SiteAdminRequiredMixin, _ListPage, TemplateView):
    """The site library: the types every tournament can copy. Superusers only. It also takes the
    library file (import) and the set that ships with the app."""

    list_name = "documents:types"
    edit_name = "documents:type_edit"
    MAX_SHOWN = 10

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action not in ("import", "import_bundled"):
            return self.create(request)
        try:
            if action == "import_bundled":
                added, updated = import_bundled()
            else:
                upload = request.FILES.get("file")
                if upload is None:
                    raise LibraryFileError(["Choose a template file to import."])
                added, updated = import_library(upload.read(MAX_BYTES + 1))
        except LibraryFileError as error:
            shown = error.errors[: self.MAX_SHOWN]
            if len(error.errors) > len(shown):
                shown.append(f"... and {len(error.errors) - len(shown)} more.")
            messages.error(request, "Nothing was imported. " + " ".join(shown))
        else:
            messages.success(request, f"Imported the templates: {added} added, {updated} updated.")
        return redirect(self.list_url())


class SiteTypesExportView(SiteAdminRequiredMixin, View):
    """The site library as a downloadable file."""

    def get(self, request, *args, **kwargs):
        response = HttpResponse(export_json(), content_type="application/json")
        response["Content-Disposition"] = 'attachment; filename="rcj-templates.json"'
        return response


class SiteTypeEditView(SiteAdminRequiredMixin, _EditPage, TemplateView):
    list_name = "documents:types"
    edit_name = "documents:type_edit"

    def post(self, request, *args, **kwargs):
        return self.save(request)


class SiteTypeRubricView(SiteAdminRequiredMixin, _RubricPage, TemplateView):
    list_name = "documents:types"
    edit_name = "documents:type_edit"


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
    """The tournament's own templates, and the library they are copied from."""

    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"

    def list_context(self):
        copies = {t.source_id: t for t in self.types() if t.source_id}
        return {
            "library": [
                {
                    "type": t,
                    "copy": copies.get(t.pk),
                    "copy_url": self.edit_url(copies[t.pk]) if t.pk in copies else "",
                    "original_url": reverse("documents:type_edit", kwargs={"pk": t.pk}),
                }
                for t in self.library()
            ],
            "archived": self.tournament.is_archived,
            "is_site_admin": self.request.user.is_superuser,
        }

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if request.POST.get("action") != "copy":
            return self.create(request)
        pk = request.POST.get("type", "")
        site = self.library().filter(pk=pk).first() if pk.isdigit() else None
        if site is None:
            messages.error(request, "That template is not in the library.")
            return redirect(self.list_url())
        (copy,) = copy_to_tournament([site], self.tournament) or (None,)
        if copy is None:
            messages.info(request, f"{site.name} is already copied to this tournament.")
        else:
            messages.success(request, f"Copied {site.name} to this tournament.")
        return redirect(self.list_url())


class TournamentTypeEditView(_TournamentPage, _EditPage, TemplateView):
    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"

    @locks_tournament
    def post(self, request, *args, **kwargs):
        return self.save(request)


class TournamentTypeRubricView(_TournamentPage, _RubricPage, TemplateView):
    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"


class TournamentTypeUpdateView(_TournamentPage, _TypePages, TemplateView):
    """ "Update from library": a confirm page, then the POST that replaces the copy's settings,
    hand-in form and rubric with its library template's current version. Documents made from the
    copy keep what they have."""

    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"

    def _copy(self):
        copy = self.get_type()
        if copy.source_id is None:
            raise Http404
        return copy

    def get(self, request, *args, **kwargs):
        copy = self._copy()
        return self.page(
            request,
            "documents/type_update.html",
            {"doc_type": copy, "source": copy.source, "cancel_url": self.edit_url(copy)},
        )

    @locks_tournament
    def post(self, request, *args, **kwargs):
        copy = self._copy()
        update_from_library(copy)
        messages.success(request, f"{copy.name} now matches the library version.")
        return redirect(self.edit_url(copy))
