"""The site interview template library (site admins only): list, create, edit and delete. A
tournament copies a template on its Templates tab; editing one here never touches a copy."""

from django.contrib import messages
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.shorturl import SiteAdminRequiredMixin
from core.web.library_copy import LibraryCopyView
from documents.rubric import points_line
from documents.scoring import payload_max_points
from documents.tabs import SITE_BASE
from interviews.editor_views import EditorMixin
from interviews.forms import TemplateForm, audience_choices
from interviews.models import InterviewTemplate
from interviews.templates_lib import copy_in_library


def _library():
    return InterviewTemplate.objects.filter(tournament__isnull=True)


class LibraryView(SiteAdminRequiredMixin, TemplateView):
    template_name = "interviews/library.html"
    http_method_names = ["get", "head", "options"]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["rows"] = [
            {
                "template": t,
                "url": reverse("interviews:library_edit", kwargs={"pk": t.pk}),
                "points": points_line(payload_max_points(t.rubric)),
            }
            for t in _library().annotate(copy_count=Count("copies"))
        ]
        return ctx


class LibraryNewView(SiteAdminRequiredMixin, View):
    """ "New template": an empty library template for everyone, opened in its editor."""

    def post(self, request, *args, **kwargs):
        name = " ".join((request.POST.get("name") or "").split())
        if not name:
            messages.error(request, "Give the new template a name.")
            return redirect("interviews:library")
        template = InterviewTemplate.objects.create(name=name[:120])
        messages.success(request, f"Created the template {template.name}.")
        return redirect("interviews:library_edit", pk=template.pk)


class LibraryCopyRowView(LibraryCopyView):
    """ "Copy" on the site library: a new library template, opened in its editor."""

    edit_route = "interviews:library_edit"

    def rows(self):
        return _library()

    def copy(self, row):
        return copy_in_library(row)


class LibraryEditView(SiteAdminRequiredMixin, EditorMixin, TemplateView):
    base_template = SITE_BASE

    def target(self):
        found = _library().filter(pk=self.kwargs["pk"]).first()
        if found is None:
            raise Http404
        return found

    def make_form(self, obj, data=None):
        return TemplateForm(data, instance=obj, audiences=audience_choices(None))

    def list_url(self):
        return reverse("interviews:library")

    def post(self, request, *args, **kwargs):
        return self.save(request)


class LibraryDeleteView(SiteAdminRequiredMixin, View):
    """Delete a library template. Tournament copies stay; they only lose "Update from
    library"."""

    def post(self, request, *args, **kwargs):
        template = get_object_or_404(_library(), pk=self.kwargs["pk"])
        template.delete()
        messages.success(request, f"Deleted {template.name}.")
        return redirect("interviews:library")
