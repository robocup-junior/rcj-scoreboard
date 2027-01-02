"""The site checklist library (site admins only): the list, "Load the RCJ templates", Copy, Delete
and the item editor. A tournament copies a row from the Library card of its Checklists tab;
editing a row never touches a copy."""

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import TemplateView

from core.mixins import SiteAdminRequiredMixin
from core.web.library_copy import (
    LibraryCopyView,
    SiteLibraryListMixin,
)
from core.web.library_copy import (
    LibraryDeleteView as _BaseLibraryDeleteView,
)
from inspection import checklists as lists
from inspection.checklists import copy_in_library, library_rows
from inspection.editor import ChecklistEditor
from inspection.library import import_bundled
from inspection.nav import HUB_SPORTS, SITE_CHECKLISTS_LIST


class LibraryView(SiteLibraryListMixin, TemplateView):
    """The site library, shaped like the site library of Documents: library tools, a saved filter
    bar (name and sport) and the checklists."""

    template_name = "inspection/library.html"
    http_method_names = ["get", "post", "head", "options"]
    list_key = SITE_CHECKLISTS_LIST
    noun = "checklist"
    category_param = "sport"
    category_label = gettext_lazy("Sport")
    category_field = "sport"

    @staticmethod
    def sport_choices():
        return [(s.value, s.label) for s in HUB_SPORTS]

    def category_choices(self):
        return dict(self.sport_choices())

    def site_rows(self):
        return library_rows()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        everything, shown, spec, state = self.resolve_site_list()
        rows = shown.annotate(
            item_count=Count("items", distinct=True), copy_count=Count("copies", distinct=True)
        )
        ctx["rows"] = [{"row": row, "url": self.edit_url(row)} for row in rows]
        ctx.update(
            type_scope=None,
            sport_choices=self.sport_choices(),
            new_for_choices=self.sport_choices(),
            **self.site_bar_context(spec, state, shown=len(ctx["rows"]), total=everything.count()),
        )
        return ctx

    @staticmethod
    def edit_url(row):
        return reverse("inspection:library_edit", kwargs={"pk": row.pk})

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "load_bundled":
            added, updated = import_bundled()
            messages.success(
                request,
                _("Loaded the RCJ templates: %(added)s added, %(updated)s updated.")
                % {"added": added, "updated": updated},
            )
            return redirect("inspection:library")
        if action != "create":
            return HttpResponseBadRequest(_("Unknown action."))
        try:
            row = lists.create_checklist(
                None, name=request.POST.get("name", ""), sport=request.POST.get("league_type", "")
            )
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("inspection:library")
        messages.success(request, _("Created the template %(name)s.") % {"name": row.name})
        return redirect("inspection:library_edit", pk=row.pk)


class LibraryCopyRowView(LibraryCopyView):
    """ "Copy" on the site library: a new library checklist, opened in its editor."""

    edit_route = "inspection:library_edit"
    rows_fn = staticmethod(library_rows)
    copy_fn = staticmethod(copy_in_library)


class LibraryDeleteView(_BaseLibraryDeleteView):
    """Delete a library checklist. Tournament copies stay and only lose "Update from library"."""

    rows_fn = staticmethod(library_rows)
    list_route = "inspection:library"


class LibraryEditView(SiteAdminRequiredMixin, TemplateView):
    template_name = "inspection/checklist_edit.html"
    http_method_names = ["get", "post", "head", "options"]

    def checklist(self):
        rows = library_rows()
        if self.request.method == "POST":
            rows = rows.select_for_update(of=("self",))
        row = rows.filter(pk=self.kwargs["pk"]).first()
        if row is None:
            raise Http404
        return row

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        checklist = self.checklist()
        ctx.update(
            checklist=checklist,
            library=True,
            can_change=True,
            editor=kwargs.get("editor") or ChecklistEditor(checklist),
            cancel_url=reverse("inspection:library"),
        )
        return ctx

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        editor = ChecklistEditor(self.checklist(), request.POST)
        if not editor.is_valid():
            return self.render_to_response(
                self.get_context_data(editor=editor), status=409 if editor.conflict else 400
            )
        editor.save()
        messages.success(request, _("Saved %(name)s.") % {"name": editor.name})
        return redirect("inspection:library")
