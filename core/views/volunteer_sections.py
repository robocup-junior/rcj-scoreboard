"""The addresses of the volunteer page's sections (``core.views.volunteer_form``): opened, each
leads to its section; posted to, one saves its section and shows the page again."""

from django.shortcuts import redirect

from core.views.volunteer_form import VolunteerFormView


class VolunteerSectionView(VolunteerFormView):
    """One section of the volunteer page."""

    section = ""
    allow_when_archived = False

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)  # first: a missing slug must answer like a private one
        # Past the form's own closed and slot manager answers: a section belongs to someone who
        # has applied already.
        return super(VolunteerFormView, self).dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        """The application form next to the section: what was posted is not for it."""
        kwargs = super().get_form_kwargs()
        kwargs.pop("data", None)
        kwargs.pop("files", None)
        return kwargs

    def back(self):
        return redirect(f"{self.url('tournament:volunteer_form')}#{self.section}")

    def get(self, request, *args, **kwargs):
        return self.back()


class VolunteerChecklistView(VolunteerSectionView):
    """``volunteer/checklist/``: the checklist on top of the page."""

    section = "checklist"
    http_method_names = ["get", "head", "options"]
