"""Qualifications (#683): the organizers' page listing them, and its create / edit / delete
forms. A role's form asks for them through ``core.views.role_requirements``.

The built-ins (Age, English) are listed but never edited or deleted here: they are the person's
own fields.
"""

from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.utils.translation import gettext as _
from django.utils.translation import pgettext_lazy
from django.views.generic import CreateView, TemplateView, UpdateView

from core.forms.qualifications import QualificationForm
from core.models import Qualification
from core.people.qualification_service import apply_level_changes, held_or_asked
from core.views.role_setup import (
    RoleEditGate,
    RolesTabsMixin,
    _SetupDeleteMixin,
    _SetupFormMixin,
    _SetupObjectMixin,
)
from core.web.crud import ConfirmDeleteView


class _QualificationMixin(RoleEditGate, _SetupObjectMixin):
    """Organizers only, like creating roles."""

    model = Qualification
    noun = "qualification"
    #: Only custom qualifications are edited or deleted: a built-in is a 404 here.
    lookup = {"person_field": ""}
    list_url_name = "tournament:qualifications"


class QualificationsView(_QualificationMixin, RolesTabsMixin, TemplateView):
    template_name = "people/qualifications.html"
    active_tab = "qualifications"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["qualifications"] = self.tournament.qualifications.annotate(
            people=Count("person_values", distinct=True),
            roles=Count("requirements", distinct=True),
        )
        return ctx


class QualificationCreateView(_QualificationMixin, _SetupFormMixin, CreateView):
    form_class = QualificationForm
    template_name = "people/qualification_form.html"
    submit_label = pgettext_lazy("button", "Create")


class QualificationUpdateView(_QualificationMixin, _SetupFormMixin, UpdateView):
    """A renamed level keeps the values and minimums naming it. Removing a level that someone
    holds or a role asks for is shown on the page first; only the confirming save clears them."""

    form_class = QualificationForm
    template_name = "people/qualification_form.html"

    def form_valid(self, form):
        removed = sorted(form.removed)
        if removed and self.request.POST.get("confirm_replace") != "1":
            held, asked = held_or_asked(self.object, removed)
            if held or asked:
                confirm = {
                    "replaces": _(
                        "the level(s) %(levels)s: held by %(people)s person(s) and asked for by "
                        "%(roles)s role(s)"
                    )
                    % {"levels": ", ".join(removed), "people": held, "roles": asked},
                    "by": _("nothing: those values and role minimums are cleared"),
                    "confirm": _("Remove and clear them"),
                }
                return self.render_to_response(
                    self.get_context_data(form=form, replace_confirm=confirm)
                )
        with transaction.atomic():
            response = super().form_valid(form)
            cleared = apply_level_changes(self.object, form.renames, form.removed)
        if cleared:
            messages.warning(
                self.request,
                _("%(count)s value(s) and role minimum(s) named a removed level, and were cleared.")
                % {"count": cleared},
            )
        return response


class QualificationDeleteView(_QualificationMixin, _SetupDeleteMixin, ConfirmDeleteView):
    def get_confirm_warning(self):
        return _(
            "This also deletes the values of %(people)s person(s) and what %(roles)s role(s) ask "
            "for it."
        ) % {
            "people": self.object.person_values.count(),
            "roles": self.object.requirements.count(),
        }
