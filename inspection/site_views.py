"""The site checklist library (site admins only): the list, "Load the RCJ templates" and the item
editor. A tournament copies a row from "From a template" on its Checklists page; editing a row
never touches a copy."""

from django.contrib import messages
from django.db.models import Count
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.shorturl import SiteAdminRequiredMixin
from inspection import checklists as lists
from inspection.library import import_bundled
from inspection.templates_lib import library_rows


class LibraryView(SiteAdminRequiredMixin, TemplateView):
    template_name = "inspection/library.html"
    http_method_names = ["get", "post", "head", "options"]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        rows = library_rows().annotate(
            item_count=Count("items", distinct=True), copy_count=Count("copies", distinct=True)
        )
        ctx["rows"] = [{"row": row, "url": self.edit_url(row)} for row in rows]
        return ctx

    @staticmethod
    def edit_url(row):
        return reverse("inspection:library_edit", kwargs={"pk": row.pk})

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") != "load_bundled":
            return HttpResponseBadRequest("Unknown action.")
        added, updated = import_bundled()
        messages.success(request, f"Loaded the RCJ templates: {added} added, {updated} updated.")
        return redirect("inspection:library")


class LibraryEditView(SiteAdminRequiredMixin, TemplateView):
    template_name = "inspection/library_edit.html"
    http_method_names = ["get", "post", "head", "options"]

    def checklist(self):
        row = library_rows().filter(pk=self.kwargs["pk"]).first()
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
            list_url=reverse("inspection:library"),
            items=list(checklist.items.order_by("position", "pk")),
            addable=lists.ADDABLE_KINDS,
            error=kwargs.get("error", ""),
        )
        return ctx

    def post(self, request, *args, **kwargs):
        try:
            message = lists.apply_edit_action(self.checklist(), request.POST)
        except KeyError:
            return HttpResponseBadRequest("Unknown action.")
        except (ValueError, TypeError) as exc:
            return self.render_to_response(self.get_context_data(error=str(exc)), status=400)
        if message:
            messages.success(request, message)
        return redirect("inspection:library_edit", pk=self.kwargs["pk"])
