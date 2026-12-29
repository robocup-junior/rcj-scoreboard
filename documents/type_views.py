"""The document type library pages: the site library (superuser) and a tournament's types
(hosts). Editing a type never touches a copy or a document; copying and "Update from library"
are the only ways a library template reaches a tournament."""

from django.contrib import messages
from django.db.models import Prefetch
from django.http import Http404, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import urlencode
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views import View
from django.views.generic import TemplateView

from core.archive import locks_tournament
from core.ids import parse_pk
from core.mixins import SiteAdminRequiredMixin
from core.models import League
from core.web.library_copy import LibraryCopyView
from core.web.nav import append_next, safe_next_url
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from documents.forms import DocumentTypeForm, audience_choices
from documents.hub import DocumentsTabMixin
from documents.library import (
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
from documents.types import (
    blank_type_fields,
    copy_in_library,
    copy_to_tournament,
    update_from_library,
)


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

    def update_url(self, doc_type):
        """The confirm page of a copy's "Update from library", back here when done."""
        url = reverse(
            "documents:tournament_type_update", kwargs=self.type_route_kwargs(pk=doc_type.pk)
        )
        return append_next(self.scoped(url), self.request.get_full_path())

    def edit_link(self, doc_type, url=None):
        """The editor of ``doc_type`` (``url``) opened from this page: Save returns here."""
        return append_next(url or self.edit_url(doc_type), self.request.get_full_path())


def _with_documents(qs):
    return qs.prefetch_related(
        Prefetch("documents", queryset=Document.objects.select_related("league"))
    )


class _ListPage(_TypePages):
    """A list of templates under one saved filter bar. A subclass says which filter it has
    (``filter_spec`` / ``narrow``), what keeps a template from being deleted (``in_use``) and
    what else the page shows (``list_context``)."""

    def list_context(self, values):
        return {}

    def filter_spec(self):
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
                "update_url": self.update_url(t) if t.source_id and self.scope_tournament() else "",
                "in_use": self.in_use(t),
            }
            for t in _with_documents(qs)
        ]

    def get(self, request, *args, **kwargs):
        spec = self.filter_spec()
        state = resolve_filters(request, self.scope_tournament(), spec)
        everything = self.types()
        shown = self.narrow(everything, state.values)
        context = {
            "types": self.rows(shown),
            "edit_name": self.edit_name,
            **self.list_context(state.values),
        }
        total = everything.count() + context.get("library_total", 0)
        count = len(context["types"]) + len(context.get("library", ()))
        context.update(self.bar_context(spec, state, shown=count, total=total))
        context.update(self.filter_context())
        return self.page(request, "documents/types.html", context)

    def delete_type(self, request):
        chosen = self.types().filter(pk=parse_pk(request.POST.get("type", "")) or 0).first()
        if chosen is None:
            raise Http404
        used = self.in_use(chosen)
        if used:
            messages.error(
                request,
                _("%(name)s cannot be deleted: %(reason)s.")
                % {"name": chosen.name, "reason": used},
            )
        else:
            chosen.delete()
            messages.success(request, _("Deleted %(name)s.") % {"name": chosen.name})
        return redirect(self.list_url())

    def audience_choices(self):
        """The "For" choices of a new template: Everyone first, then the sports in the sidebar's
        order, limited to those the caller may file under."""
        return audience_choices(self.form_sports())

    def create(self, request):
        name = (request.POST.get("name") or "").strip()
        if not name:
            messages.error(request, _("Give the new template a name."))
            return redirect(self.list_url())
        offered = [value for value, _label in self.audience_choices()]
        posted = request.POST.get("audience")
        # A committee files its new template under its own sport (it edits only those).
        audience = posted if posted in offered else (offered[0] if offered else "")
        created = DocumentType.objects.create(
            tournament=self.scope_tournament(),
            audience=audience,
            **blank_type_fields(name),
        )
        messages.success(request, _("Created the template %(name)s.") % {"name": created.name})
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
            tabs_label=_("Template editor"),
            cancel_url=self.return_url(request),
            is_document=False,
            doc_type=chosen,
            update_url=append_next(
                self.scoped(
                    reverse(
                        "documents:tournament_type_update",
                        kwargs=self.type_route_kwargs(pk=chosen.pk),
                    )
                ),
                safe_next_url(request),
            )
            if self.scope_tournament() and chosen.source_id
            else "",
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

    def save(self, request):
        """One save for the whole editor: settings, blocks and rubric together, or nothing."""
        chosen = self.get_type()
        form = DocumentTypeForm(request.POST, instance=chosen, sports=self.form_sports())
        rubric = PostedRubric(request.POST)
        if save_editor(form, rubric, self._store_rubric):
            messages.success(request, _("Template saved."))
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
        return {self.EVERYONE: _("Everyone"), **dict(League.Type.ordered_choices())}

    def filter_spec(self):
        choices = self.for_choices()
        return FilterSpec(
            key=SITE_TYPES_LIST,
            fields={"q": clean_text, "audience": lambda raw: raw if raw in choices else None},
        )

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
            choices=(("audience", _("For"), self.for_choices()),),
        )

    def filter_context(self):
        return {"for_choices": self.for_choices()}

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "delete":
            return self.delete_type(request)
        if action not in ("import", "load_bundled"):
            return self.create(request)
        try:
            if action == "load_bundled":
                added, updated = import_bundled()
            else:
                upload = request.FILES.get("file")
                if upload is None:
                    raise LibraryFileError([_("Choose a template file to import.")])
                added, updated = import_library(upload.read(MAX_BYTES + 1))
        except LibraryFileError as error:
            shown = error.errors[: self.MAX_SHOWN]
            if len(error.errors) > len(shown):
                more = len(error.errors) - len(shown)
                shown.append(_("... and %(count)s more.") % {"count": more})
            messages.error(
                request,
                _("Nothing was imported. %(problems)s") % {"problems": " ".join(shown)},
            )
        else:
            messages.success(
                request,
                _("Imported the templates: %(added)s added, %(updated)s updated.")
                % {"added": added, "updated": updated},
            )
        return redirect(self.list_url())


class SiteTypeCopyView(LibraryCopyView):
    """ "Copy" on the site library: a new library template, opened in its editor."""

    edit_route = "documents:type_edit"

    def rows(self):
        return DocumentType.objects.filter(tournament__isnull=True)

    def copy(self, row):
        return copy_in_library(row)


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


class TournamentTypesView(_TournamentPage, _ListPage, TemplateView):
    """The tournament's own templates, and the library they are copied from."""

    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"
    #: Leagues named beside "In use by N documents" before the note falls back to the count.
    MAX_LEAGUES_NAMED = 3

    def league_choices(self):
        return self.leagues()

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

    def filter_spec(self):
        mine = {league.pk for league in self.league_choices()}
        return FilterSpec(
            key=sport_key(TYPES_LIST, self.sport),
            fields={"q": clean_text, "league": leagues_cleaner(self.tournament, within=mine)},
            multi=frozenset({"league"}),
            carry=("sport",),
        )

    def narrow(self, qs, values):
        """A league filter shows the templates offered to those leagues: Everyone's and each
        league's sport (as ``templates_for_league``)."""
        qs = super().narrow(qs, values)
        if "league" in values:
            sports = {league.league_type for league in values["league"]}
            qs = qs.filter(audience__in=["", *sports])
        return qs

    def filter_context(self):
        from core.web.library_copy import choose_audience

        offered = self.audience_choices()
        return {
            "league_groups": league_filter_groups(self.league_choices()),
            "new_for_choices": offered,
            "new_for": choose_audience(self.sport, offered),
        }

    def bar_context(self, spec, state, *, shown, total):
        context = super().bar_context(spec, state, shown=shown, total=total)
        context["selected_leagues"] = sorted(lg.pk for lg in state.values.get("league", []))
        return context

    def in_use(self, doc_type):
        documents = list(doc_type.documents.all())
        if not documents:
            return ""
        leagues = sorted({d.league.abbrev for d in documents})
        used = ngettext(
            "In use by %(count)s document", "In use by %(count)s documents", len(documents)
        ) % {"count": len(documents)}
        return f"{used} ({', '.join(leagues)})" if len(leagues) <= self.MAX_LEAGUES_NAMED else used

    def list_context(self, values):
        from core.web.library_copy import library_entries

        library = self.narrow(self.library(), values)
        return {
            "library": library_entries(
                library,
                self.types(),
                item_key="type",
                original_url_fn=lambda t: self.edit_link(
                    t, reverse("documents:type_edit", kwargs={"pk": t.pk})
                ),
                copy_url_fn=self.edit_link,
            ),
            "library_total": self.library().count(),
            "archived": self.tournament.is_archived,
            "is_site_admin": self.request.user.is_superuser,
        }

    @locks_tournament
    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "delete":
            return self.delete_type(request)
        if action != "copy":
            return self.create(request)
        from core.web.library_copy import copy_library_item

        copy_library_item(
            request,
            library_qs=self.library(),
            pk_param="type",
            noun="template",
            copy_fn=lambda site: copy_to_tournament([site], self.tournament),
        )
        return redirect(self.list_url())


class TournamentTypeEditView(_TournamentPage, _EditPage, TemplateView):
    list_name = "documents:tournament_types"
    edit_name = "documents:tournament_type_edit"

    @locks_tournament
    def post(self, request, *args, **kwargs):
        return self.save(request)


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
            {
                "doc_type": copy,
                "source": copy.source,
                "cancel_url": append_next(self.edit_url(copy), safe_next_url(request)),
            },
        )

    @locks_tournament
    def post(self, request, *args, **kwargs):
        copy = self._copy()
        update_from_library(copy)
        messages.success(
            request, _("%(name)s now matches the library version.") % {"name": copy.name}
        )
        return redirect(append_next(self.edit_url(copy), safe_next_url(request)))
