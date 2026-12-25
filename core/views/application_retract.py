"""Retracting an application (``core.people.retract``): the volunteer asks, the organizers delete.

``VolunteerRetractView`` is the volunteer's request (with an optional reason) and its cancel;
``ApplicationDeleteView`` is the organizers' confirm on the person's page, the one way an
application is deleted, whether or not a request is pending.
"""

from functools import cached_property

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.activity.audit import audit_context
from core.archive import lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.forms.applications import ApplicationDeleteForm, RetractRequestForm
from core.mixins import LoginRequiredVisibleMixin
from core.models import ApplicationMarker
from core.people.applications import person_sports
from core.people.managers import managers
from core.people.onsite import onsite_delete_refusal
from core.people.referee_loss import referee_delete_loss, referee_delete_refusal
from core.people.retract import (
    RetractRefused,
    cancel_retraction,
    delete_application,
    deletion_refusal,
    request_retraction,
    retractable,
    retraction_refusal,
)
from core.ratelimit import submit_budget_spent
from core.roles import Cap
from core.views.people import _PersonScopedMixin
from core.web.crud import ConfirmDeleteView
from core.web.toasts import toast
from soccer.models import Referee


class VolunteerRetractView(LoginRequiredVisibleMixin, TemplateView):
    """``/t/<slug>/volunteer/retract/``: the volunteer asks the organizers to delete their
    application (a reason is optional), or cancels the pending request (``cancel`` posted).
    Shown and accepted only while the application may go (``retractable``, nothing ``helped``)."""

    template_name = "people/volunteer_retract.html"

    def _back(self):
        return redirect("tournament:volunteer_form", slug=self.tournament.slug)

    def get(self, request, *args, **kwargs):
        person = self.tournament.people.filter(user=request.user).first()
        if refusal := retraction_refusal(person):
            messages.info(request, refusal)
            return self._back()
        if person.retraction_requested_at is not None:
            return self._back()  # the application page shows the pending request
        return self.render_to_response(self.get_context_data(form=RetractRequestForm()))

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        form = RetractRequestForm(request.POST)
        cancel = "cancel" in request.POST
        # A new request counts against the application form's budget; Cancel never does, so a
        # volunteer who used it up can still take a pending request back.
        if not cancel and submit_budget_spent(request):
            messages.error(request, "You sent too many requests. Try again in an hour.")
            return self.render_to_response(self.get_context_data(form=form), status=429)
        if not cancel and not form.is_valid():
            return self.render_to_response(self.get_context_data(form=form))
        try:
            with transaction.atomic():
                lock_tournament(tournament.pk)
                person = tournament.people.filter(user=request.user).first()
                if cancel:
                    if person is not None and cancel_retraction(person):
                        messages.success(
                            request, "You cancelled your request to retract your application."
                        )
                    return self._back()
                if person is None or person.retraction_requested_at is None:
                    request_retraction(person, form.cleaned_data["reason"])
                    _tell(person)
        except RetractRefused as exc:
            messages.info(request, str(exc))
            return self._back()
        messages.success(
            request,
            "Your request to retract your application went to the organizers. They delete it; "
            "until then you can cancel the request here.",
        )
        return self._back()


def _tell(person) -> None:
    """The organizers and the committees of the person's sports hear of the request, once each.
    The reason stays on the person (organizers only), never in the toast."""
    text = (
        f"{person.full_name} asked to retract their application to {person.tournament.name}. "
        "See their page under Volunteer applications."
    )
    told = managers(person.tournament, Cap.VOLUNTEERS_MANAGE, *person_sports(person))
    toast(told.exclude(pk=person.user_id), text)


class ApplicationDeleteView(TournamentLockedPostMixin, _PersonScopedMixin, TemplateView):
    """``people/<pk>/delete-application/``: an organizer deletes an application for good, as
    retracted or as a no-show, and the marker is recorded (``delete_application``). Refused,
    with the reason, when the person has helped or never applied. ``?kind=no_show`` (from the
    On site desk) starts on "Did not show up"."""

    template_name = "people/application_delete.html"

    def get_context_data(self, **kwargs):
        person = self.person
        initial = {"reason": person.retraction_reason}
        if self.request.GET.get("kind") in ApplicationMarker.Kind.values:
            initial["kind"] = self.request.GET["kind"]
        kwargs.setdefault("form", ApplicationDeleteForm(initial=initial))
        return super().get_context_data(
            person=person,
            confirm_refused=deletion_refusal(person),
            back_url=self.url("tournament:person_edit", pk=person.pk),
            **kwargs,
        )

    def locked_post(self, request, *args, **kwargs):
        self.__dict__.pop("person", None)  # read again under the lock
        form = ApplicationDeleteForm(request.POST)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(form=form))
        person = self.person
        name, user = person.full_name, person.user
        try:
            with audit_context(additional_data={"reason": "an organizer deleted the application"}):
                delete_application(
                    person,
                    kind=form.cleaned_data["kind"],
                    reason=form.cleaned_data["reason"],
                    by=request.user,
                )
        except RetractRefused as exc:
            messages.error(request, str(exc))
            return redirect(self.url("tournament:person_edit", pk=person.pk))
        if user is not None:
            toast([user], f"The organizers deleted your application to {self.tournament.name}.")
        messages.success(request, f"Deleted the application of {name}.")
        return redirect(self.url("tournament:people"))


class PersonDeleteView(_PersonScopedMixin, ConfirmDeleteView):
    """``people/<pk>/delete/``, Everyone's row Delete: a person the organizers added, or a
    declined one, is deleted plainly; an application goes to Delete application, the one way
    an application is deleted (marker included)."""

    def get_success_url(self):
        return self.url("tournament:people")

    def get_confirm_heading(self):
        return f"Delete {self.object.full_name}?"

    @cached_property
    def _refusal(self) -> str | None:  # once per request: the refusal page asks again
        return referee_delete_refusal(self.object) or onsite_delete_refusal(self.object)

    def check_deletable(self) -> str | None:  # a referee's seat or an on-site record keeps them
        return self._refusal

    def form_valid(self, form):
        # Their referee has no match or calendar-item seat (``check_deletable``): it goes
        # first, as the person may not be deleted while it exists.
        Referee.objects.filter(person=self.object).delete()
        return super().form_valid(form)

    def get_confirm_warning(self):
        warning = (
            "Their roles, preferences and ticked experience go with them, and with their "
            "roles the permissions those roles gave their sign-in account."
        )
        loss = None if self._refusal else referee_delete_loss(self.object)
        return f"{warning} {loss}" if loss else warning

    def _application(self):
        if retractable(self.person):
            return redirect(self.url("tournament:application_delete", pk=self.person.pk))
        return None

    def get(self, request, *args, **kwargs):
        return self._application() or super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        return self._application() or super().post(request, *args, **kwargs)
