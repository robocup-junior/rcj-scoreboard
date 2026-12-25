"""The site interview template library (site admins only): list, create, edit and delete. A
tournament copies a template on its Templates tab; editing one here never touches a copy."""

from django.contrib import messages
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View
from django.views.generic import TemplateView

from core.mixins import SiteAdminRequiredMixin
from core.web.library_views import LibraryCopyView, LibraryRowDeleteView
from documents.rubric import points_line
from documents.scoring import payload_max_points
from documents.tabs import SITE_BASE
from interviews.editor_views import EditorMixin
from interviews.forms import TemplateForm, audience_choices
from interviews.models import InterviewTemplate
from interviews.templates_lib import LIBRARY


class LibraryView(SiteAdminRequiredMixin, TemplateView):
    template_name = "interviews/library.html"
    http_method_names = ["get", "head", "options"]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["rows"] = [
            {
                "row": t,
                "url": reverse("interviews:library_edit", kwargs={"pk": t.pk}),
                "points": points_line(payload_max_points(t.rubric)),
            }
            for t in LIBRARY.rows().annotate(copy_count=Count("copies"))
        ]
        ctx["copy_route"] = "interviews:library_copy"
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
    library = LIBRARY
    edit_route = "interviews:library_edit"


class LibraryEditView(SiteAdminRequiredMixin, EditorMixin, TemplateView):
    base_template = SITE_BASE

    def target(self):
        found = LIBRARY.rows().filter(pk=self.kwargs["pk"]).first()
        if found is None:
            raise Http404
        return found

    def make_form(self, obj, data=None):
        return TemplateForm(data, instance=obj, audiences=audience_choices(None))

    def list_url(self):
        return reverse("interviews:library")


class LibraryDeleteView(LibraryRowDeleteView):
    library = LIBRARY
    list_route = "interviews:library"
