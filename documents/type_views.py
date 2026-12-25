"""The document type library pages: the site library (superuser) and a tournament's types
(hosts). Editing a type never touches a copy or a document; copying and "Update from library"
are the only ways a library template reaches a tournament."""

from django.contrib import messages
from django.db.models import Prefetch
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import SiteAdminRequiredMixin
from core.models import League
from core.web.library_views import LibraryCopyView, copy_to_tournament, library_card, posted_row
from core.web.nav import append_next, safe_next_url
from core.web.post_actions import PostActions
from core.web.responses import attachment
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    resolve_filters,
)
from documents.forms import DocumentTypeForm, audience_choices
from documents.hub import DocumentsTabMixin
from documents.library import (
    LIBRARY,
    MAX_BYTES,
    LibraryFileError,
    export_json,
    import_bundled,
    import_library,
)
from documents.models import Document, DocumentType
from documents.nav import SITE_TYPES_LIST, TYPES_LIST
from documents.rubric import PostedRubric, points_line
from documents.scoring import payload_max_points
from documents.tabs import SITE_BASE, TOURNAMENT_BASE, editor_context, save_editor
from documents.types import blank_type_fields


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
        return LIBRARY.rows(self.scope_tournament())

    def library(self):
        return LIBRARY.rows()

    def form_sports(self):
        """The sports the caller may file a template under; None means every sport (and Everyone)."""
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

    def scoped(self, url):
        """``url`` in the sport the page was opened in (``?sport=``), so the sidebar entry and
        the sport's leagues follow."""
        sport = getattr(self, "sport", "")
        return f"{url}{'&' if '?' in url else '?'}{urlencode({'sport': sport})}" if sport else url

    def edit_url(self, doc_type):
        return self.scoped(reverse(self.edit_name, kwargs=self.type_route_kwargs(pk=doc_type.pk)))

    def update_url(self, doc_type, back) -> str:
        """The confirm page of "Update from library", then ``back``; empty unless ``doc_type`` is a
        tournament's copy."""
        if not (self.scope_tournament() and doc_type.source_id):
            return ""
        url = reverse(
            "documents:tournament_type_update", kwargs=self.type_route_kwargs(pk=doc_type.pk)
        )
        return append_next(self.scoped(url), back)

    def edit_link(self, doc_type, url=None):
        """The editor of ``doc_type`` (``url``) opened from this page: Save returns here."""
        return append_next(url or self.edit_url(doc_type), self.request.get_full_path())


def _with_documents(qs):
    return qs.prefetch_related(
        Prefetch("documents", queryset=Document.objects.select_related("league"))
    )


class _ListPage(PostActions, _TypePages):
    """A list of templates under one saved filter bar. A subclass says which filter it has
    (``filters`` / ``narrow``), what keeps a template from being deleted (``in_use``) and
    what else the page shows (``list_context``)."""

    default_action = "create"

    def list_context(self, values):
        return {}

    def filters(self) -> tuple:
        """The ``(spec, state)`` of the saved filter bar."""
        raise NotImplementedError

    def narrow(self, qs, values):
        """``qs`` limited to what the bar's ``values`` ask for."""
        if "q" in values:
            qs = qs.filter(name__icontains=values["q"])
        return qs

    def bar_context(self, spec, state, *, shown, total):
        return filter_bar_context(spec, state, shown=shown, total=total, noun="template")

    def filter_context(self):
        return {}

    def in_use(self, doc_type):
        """What stops ``doc_type`` from being deleted ("" when nothing does)."""
        return ""

    def rows(self, qs):
        return [
            {
                "type": t,
                "url": self.edit_link(t),
                "update_url": self.update_url(t, self.request.get_full_path()),
                "in_use": self.in_use(t),
            }
            for t in _with_documents(qs)
        ]

    def get(self, request, *args, **kwargs):
        spec, state = self.filters()
        everything = self.types()
        shown = self.narrow(everything, state.values)
        context = {
            "types": self.rows(shown),
            **self.list_context(state.values),
        }
        total = everything.count() + context.get("library_total", 0)
        count = len(context["types"]) + len(context.get("library", {}).get("rows", ()))
        context.update(self.bar_context(spec, state, shown=count, total=total))
        context.update(self.filter_context())
        return self.page(request, "documents/types.html", context)

    def do_delete(self, request):
        chosen = posted_row(request, "type", self.types())
        if chosen is None:
            raise Http404
        used = self.in_use(chosen)
        if used:
            messages.error(request, f"{chosen.name} cannot be deleted: {used}.")
        else:
            chosen.delete()
            messages.success(request, f"Deleted {chosen.name}.")
        return redirect(self.list_url())

    def audience_choices(self):
        """The "For" choices of a new template: Everyone first, then the sports in the sidebar's
        order, limited to those the caller may file under."""
        return audience_choices(self.form_sports())

    def do_create(self, request):
        name = (request.POST.get("name") or "").strip()
        if not name:
            messages.error(request, "Give the new template a name.")
            return redirect(self.list_url())
        offered = [value for value, _ in self.audience_choices()]
        posted = request.POST.get("audience")
        # A committee files its new template under its own sport (it edits only those).
        audience = posted if posted in offered else (offered[0] if offered else "")
        created = DocumentType.objects.create(
            tournament=self.scope_tournament(),
            audience=audience,
            **blank_type_fields(name),
        )
        messages.success(request, f"Created the template {created.name}.")
        return redirect(append_next(self.edit_url(created), self.list_url()))

    def list_url(self):
        return reverse(self.list_name, kwargs=self.type_route_kwargs())


class _EditPage(_TypePages):
    def edit_page(self, request, chosen, form, status=200, rubric=None):
        context = editor_context(
            request,
            form=form,
            rubric=rubric,
            saved_blocks=chosen.blocks,
            rubric_seed=chosen.rubric,
            points=points_line(payload_max_points(chosen.rubric)),
            name=chosen.name,
            heading=chosen.name,
            tabs_url=self.edit_url(chosen),
            tabs_label="Template editor",
            cancel_url=self.return_url(request),
            is_document=False,
            doc_type=chosen,
            update_url=self.update_url(chosen, safe_next_url(request)),
        )
        return self.page(request, "documents/editor.html", context, status=status)

    def return_url(self, request):
        """Where Save and Cancel go: the page the editor was opened from, else the list."""
        return safe_next_url(request) or reverse(self.list_name, kwargs=self.type_route_kwargs())

    def get(self, request, *args, **kwargs):
        chosen = self.get_type()
        return self.edit_page(
            request, chosen, DocumentTypeForm(instance=chosen, sports=self.form_sports())
        )

    @staticmethod
    def _store_rubric(saved, payload):
        saved.rubric = payload
        saved.save(update_fields=["rubric"])

    def post(self, request, *args, **kwargs):
        """One save for the whole editor: settings, blocks and rubric together, or nothing."""
        chosen = self.get_type()
        form = DocumentTypeForm(request.POST, instance=chosen, sports=self.form_sports())
        rubric = PostedRubric(request.POST)
        if save_editor(form, rubric, self._store_rubric):
            messages.success(request, "Template saved.")
            return redirect(self.return_url(request))
        return self.edit_page(request, chosen, form, status=form.invalid_status, rubric=rubric)


class SiteTypesView(SiteAdminRequiredMixin, _ListPage, TemplateView):
    """The site library: the types every tournament can copy. Superusers only. It also takes the
    library file (import)."""

    list_name = "documents:types"
    edit_name = "documents:type_edit"
    MAX_SHOWN = 10
    #: The "For" select: everyone's templates, then one per sport (outside a tournament there
    #: are no leagues to pick).
    EVERYONE = "everyone"

    def for_choices(self):
        return {self.EVERYONE: "Everyone", **dict(League.Type.ordered_choices())}

    def filters(self):
        choices = self.for_choices()
        spec = FilterSpec(
            key=SITE_TYPES_LIST,
            fields={"q": clean_text, "audience": lambda raw: raw if raw in choices else None},
        )
        return spec, resolve_filters(self.request, None, spec)

    def narrow(self, qs, values):
        qs = super().narrow(qs, values)
        if "audience" in values:
            audience = values["audience"]
            qs = qs.filter(audience="" if audience == self.EVERYONE else audience)
        return qs

    def bar_context(self, spec, state, *, shown, total):
        return filter_bar_context(
            spec,
            state,
            shown=shown,
            total=total,
            noun="template",
            choices=(("audience", "For", self.for_choices()),),
        )

    def filter_context(self):
        return {"for_choices": self.for_choices()}

    def do_load_bundled(self, request):
        return self._imported(request, import_bundled)

    def do_import(self, request):
        def load():
            upload = request.FILES.get("file")
            if upload is None:
                raise LibraryFileError(["Choose a template file to import."])
            return import_library(upload.read(MAX_BYTES + 1))

        return self._imported(request, load)

    def _imported(self, request, load):
        try:
            added, updated = load()
        except LibraryFileError as error:
            shown = error.errors[: self.MAX_SHOWN]
            if len(error.errors) > len(shown):
                shown.append(f"... and {len(error.errors) - len(shown)} more.")
            messages.error(request, "Nothing was imported. " + " ".join(shown))
        else:
            messages.success(request, f"Imported the templates: {added} added, {updated} updated.")
        return redirect(self.list_url())


class SiteTypeCopyView(LibraryCopyView):
    """ "Copy" on the site library: a new library template, opened in its editor."""

    library = LIBRARY
    edit_route = "documents:type_edit"


class SiteTypesExportView(SiteAdminRequiredMixin, View):
    """The site library as a downloadable file."""

    def get(self, request, *args, **kwargs):
        return attachment(export_json(), "application/json", "rcj-templates.json")


class SiteTypeEditView(SiteAdminRequiredMixin, _EditPage, TemplateView):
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
        """Hosts see every template; anyone else only those for a sport they hold DOCS_CONFIGURE
        in (Everyone's are the hosts')."""
        sports = self.form_sports()
        return qs if sports is None else qs.filter(audience__in=sports)

    def types(self):
        return self._sport_filter(super().types())

    def library(self):
        return self._sport_filter(super().library())

    def tab_context(self):
        return super().get_context_data()


class TournamentTypesView(TournamentLockedPostMixin, _TournamentPage, _ListPage, TemplateView):
    """The tournament's own templates, and the library they are copied from."""

    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"
    #: Leagues named beside "In use by N documents" before the note falls back to the count.
    MAX_LEAGUES_NAMED = 3

    def _in_sport(self, qs):
        """Inside ``?sport=``, the templates usable there: Everyone's and that sport's."""
        return qs.filter(audience__in=["", self.sport]) if self.sport else qs

    def types(self):
        return self._in_sport(super().types())

    def library(self):
        return self._in_sport(super().library())

    def list_url(self):
        url = super().list_url()
        return f"{url}?sport={self.sport}" if self.sport else url

    def filters(self):
        return self.saved_filter(TYPES_LIST, q=clean_text, league=self.clean_leagues)

    def narrow(self, qs, values):
        """A league filter shows the templates offered to those leagues: Everyone's and each
        league's sport (as ``templates_for_league``)."""
        qs = super().narrow(qs, values)
        if "league" in values:
            sports = {league.league_type for league in values["league"]}
            qs = qs.filter(audience__in=["", *sports])
        return qs

    def filter_context(self):
        offered = self.audience_choices()
        values = [value for value, _ in offered]
        chosen = self.sport if self.sport in values else (values[0] if values else "")
        return {
            "new_for_choices": offered,
            "new_for": chosen,
        }

    def bar_context(self, spec, state, *, shown, total):
        return self.filter_bar(spec, state, shown=shown, total=total, noun="template")

    def in_use(self, doc_type):
        documents = list(doc_type.documents.all())
        if not documents:
            return ""
        leagues = sorted({d.league.abbrev for d in documents})
        named = f" ({', '.join(leagues)})" if len(leagues) <= self.MAX_LEAGUES_NAMED else ""
        return f"In use by {len(documents)} document{'s' if len(documents) != 1 else ''}{named}"

    def list_context(self, values):
        return {
            "library": library_card(
                self.narrow(self.library(), values),
                self.types(),
                {"Year": lambda t: t.year or "", "For": DocumentType.get_audience_display},
                copy_url=self.edit_link,
                original_url=lambda t: self.edit_link(
                    t, reverse("documents:type_edit", kwargs={"pk": t.pk})
                ),
            ),
            "library_total": self.library().count(),
            "archived": self.tournament.is_archived,
            "is_site_admin": self.request.user.is_superuser,
        }

    def do_copy(self, request):
        site = posted_row(request, "type", self.library())
        copy_to_tournament(request, LIBRARY, site, self.tournament, "template")
        return redirect(self.list_url())


class TournamentTypeEditView(TournamentLockedPostMixin, _TournamentPage, _EditPage, TemplateView):
    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"


class TournamentTypeUpdateView(
    TournamentLockedPostMixin, _TournamentPage, _TypePages, TemplateView
):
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
            {
                "doc_type": copy,
                "source": copy.source,
                "cancel_url": append_next(self.edit_url(copy), safe_next_url(request)),
            },
        )

    def locked_post(self, request, *args, **kwargs):
        copy = self._copy()
        LIBRARY.update(copy)
        messages.success(request, f"{copy.name} now matches the library version.")
        return redirect(append_next(self.edit_url(copy), safe_next_url(request)))
