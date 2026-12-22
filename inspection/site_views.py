"""The site checklist library (site admins only): the list, "Load the RCJ templates", Copy, Delete
and the item editor. A tournament copies a row from the Library card of its Checklists tab;
editing a row never touches a copy."""

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.shorturl import SiteAdminRequiredMixin
from core.web.library_copy import LibraryCopyView
from core.web.saved_filters import FilterSpec, clean_text, filter_bar_context, resolve_filters
from inspection import checklists as lists
from inspection.editor import ChecklistEditor
from inspection.library import import_bundled
from inspection.nav import HUB_SPORTS, SITE_CHECKLISTS_LIST
from inspection.templates_lib import copy_in_library, library_rows


class LibraryView(SiteAdminRequiredMixin, TemplateView):
    """The site library, shaped like the site library of Documents: library tools, a saved filter
    bar (name and sport) and the checklists."""

    template_name = "inspection/library.html"
    http_method_names = ["get", "post", "head", "options"]

    @staticmethod
    def sport_choices():
        return [(s.value, s.label) for s in HUB_SPORTS]

    def filter_spec(self):
        choices = dict(self.sport_choices())
        return FilterSpec(
            key=SITE_CHECKLISTS_LIST,
            fields={"q": clean_text, "sport": lambda raw: raw if raw in choices else None},
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        spec = self.filter_spec()
        state = resolve_filters(self.request, None, spec)
        everything = library_rows()
        shown = everything
        if "q" in state.values:
            shown = shown.filter(name__icontains=state.values["q"])
        if "sport" in state.values:
            shown = shown.filter(sport=state.values["sport"])
        rows = shown.annotate(
            item_count=Count("items", distinct=True), copy_count=Count("copies", distinct=True)
        )
        ctx["rows"] = [{"row": row, "url": self.edit_url(row)} for row in rows]
        ctx.update(
            type_scope=None,
            sport_choices=self.sport_choices(),
            new_for_choices=self.sport_choices(),
            **filter_bar_context(
                spec,
                state,
                shown=len(ctx["rows"]),
                total=everything.count(),
                noun="checklist",
                choices=(("sport", "Sport", dict(self.sport_choices())),),
            ),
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
                request, f"Loaded the RCJ templates: {added} added, {updated} updated."
            )
            return redirect("inspection:library")
        if action != "create":
            return HttpResponseBadRequest("Unknown action.")
        try:
            row = lists.create_checklist(
                None, name=request.POST.get("name", ""), sport=request.POST.get("league_type", "")
            )
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("inspection:library")
        messages.success(request, f"Created the template {row.name}.")
        return redirect("inspection:library_edit", pk=row.pk)


class LibraryCopyRowView(LibraryCopyView):
    """ "Copy" on the site library: a new library checklist, opened in its editor."""

    edit_route = "inspection:library_edit"

    def rows(self):
        return library_rows()

    def copy(self, row):
        return copy_in_library(row)


class LibraryDeleteView(SiteAdminRequiredMixin, View):
    """Delete a library checklist. No point or recorded inspection belongs to a library row, so it
    always goes; tournament copies stay as they are and only lose their "Update from library"
    (their ``source`` is cleared), as for the other libraries. A rulebook category resolves to
    its bundled row (``checklists.library_row``): once every row of a category is gone, the
    checks are read from the bundled file and the next league of that category loads only the
    missing bundled template."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        row = get_object_or_404(library_rows(), pk=kwargs["pk"])
        row.delete()
        messages.success(request, f"Deleted {row.name}.")
        return redirect("inspection:library")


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
        messages.success(request, f"Saved {editor.name}.")
        return redirect("inspection:library")
