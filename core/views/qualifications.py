"""Qualifications (#683): the organizers' page listing them, and its create / edit / delete
forms. A role's form asks for them through ``core.views.role_requirements``.

The built-ins (Age, English) are listed but never edited or deleted here: they are the person's
own fields.
"""

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.views.generic import CreateView, TemplateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.forms.qualifications import QualificationForm
from core.models import Qualification
from core.people.qualification_service import drop_lost_levels
from core.views.people import _SetupDeleteMixin, _SetupFormMixin, _SetupObjectMixin
from core.views.role_gates import RoleEditGate
from core.web.crud import ConfirmDeleteView


class _QualificationMixin(RoleEditGate, _SetupObjectMixin):
    """Organizers only, like creating roles."""

    model = Qualification
    noun = "qualification"
    #: Only custom qualifications are edited or deleted: a built-in is a 404 here.
    lookup = {"person_field": ""}

    def get_success_url(self):
        return self.url("tournament:qualifications")


class QualificationsView(_QualificationMixin, TemplateView):
    template_name = "people/qualifications.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["qualifications"] = self.tournament.qualifications.annotate(
            people=Count("person_values", distinct=True),
            roles=Count("requirements", distinct=True),
        )
        return ctx


class QualificationCreateView(
    _QualificationMixin, TournamentLockedPostMixin, _SetupFormMixin, CreateView
):
    form_class = QualificationForm
    submit_label = "Create"


class QualificationUpdateView(
    _QualificationMixin, TournamentLockedPostMixin, _SetupFormMixin, UpdateView
):
    form_class = QualificationForm

    def form_valid(self, form):
        old_levels = Qualification.objects.values_list("levels", flat=True).get(pk=self.object.pk)
        with transaction.atomic():
            response = super().form_valid(form)
            cleared = drop_lost_levels(self.object, old_levels)
        if cleared:
            messages.warning(
                self.request,
                f"{cleared} value(s) and role minimum(s) named a level that is gone, and were "
                "cleared.",
            )
        return response


class QualificationDeleteView(_QualificationMixin, _SetupDeleteMixin, ConfirmDeleteView):
    def get_confirm_warning(self):
        return (
            f"This also deletes the values of {self.object.person_values.count()} person(s) and "
            f"what {self.object.requirements.count()} role(s) ask for it."
        )
