"""Retracting an application (``core.people.retract``): the volunteer asks, the organizers delete.

``VolunteerRetractView`` is the volunteer's request (with an optional reason) and its cancel;
``ApplicationDeleteView`` is the organizers' confirm on the person's page, the one way an
application is deleted, whether or not a request is pending.
"""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.views.generic import TemplateView
from django_ratelimit.core import is_ratelimited

from core.activity.audit import audit_context
from core.archive import TournamentArchived, lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.forms.retract import ApplicationDeleteForm, RetractRequestForm
from core.mixins import LoginRequiredVisibleMixin, archived_response
from core.models import PendingToast
from core.people.models import Person
from core.people.retract import (
    LOCKED_LINE,
    RetractRefused,
    can_retract,
    cancel_retraction,
    delete_application,
    deletion_refusal,
    request_retraction,
    retractable,
    retraction_recipients,
)
from core.views.people import PersonDeleteView, _PersonScopedMixin
from core.views.volunteer_form import _RATELIMIT_GROUP, SUBMIT_RATE


class VolunteerRetractView(LoginRequiredVisibleMixin, TemplateView):
    """``/t/<slug>/volunteer/retract/``: the volunteer asks the organizers to delete their
    application (a reason is optional), or cancels the pending request (``cancel`` posted).
    Shown and accepted only while the application may go (``retractable``, nothing ``helped``)."""

    template_name = "people/volunteer_retract.html"

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)  # first: a missing slug must answer like a private one
        return super().dispatch(request, *args, **kwargs)

    def _back(self):
        return redirect("tournament:volunteer_form", slug=self.tournament.slug)

    def _refusal(self, person) -> str | None:
        """Why ``person`` may not ask (None: they may)."""
        if person is None:
            return "You have no application here."
        if not retractable(person):
            if person.status == Person.Status.DECLINED:
                return "Your request was declined, so there is nothing to retract."
            return "The organizers added you, so only they change or remove you."
        if not can_retract(person):
            return LOCKED_LINE
        return None

    def get(self, request, *args, **kwargs):
        person = self.tournament.people.filter(user=request.user).first()
        if refusal := self._refusal(person):
            messages.info(request, refusal)
            return self._back()
        if person.retraction_requested_at is not None:
            return self._back()  # the application page shows the pending request
        return self.render_to_response(self.get_context_data(form=RetractRequestForm()))

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        form = RetractRequestForm(request.POST)
        cancel = "cancel" in request.POST
        if is_ratelimited(
            request,
            group=_RATELIMIT_GROUP,  # the application form's limiter: one budget for both
            key="user",
            rate=SUBMIT_RATE,
            method="POST",
            increment=True,
        ):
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
                if refusal := self._refusal(person):
                    messages.info(request, refusal)
                    return self._back()
                if person.retraction_requested_at is None:
                    request_retraction(person, form.cleaned_data["reason"])
                    _tell(person)
        except RetractRefused as exc:
            messages.error(request, str(exc))
            return self._back()
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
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
    PendingToast.objects.bulk_create(
        PendingToast(recipient=user, level=PendingToast.Level.INFO, text=text)
        for user in retraction_recipients(person)
    )


class ApplicationDeleteView(TournamentLockedPostMixin, _PersonScopedMixin, TemplateView):
    """``people/<pk>/delete-application/``: an organizer deletes an application for good, as
    retracted or as a no-show, and the marker is recorded (``delete_application``). Refused,
    with the reason, when the person has helped or never applied."""

    template_name = "people/application_delete.html"

    def get_context_data(self, **kwargs):
        person = self.person
        kwargs.setdefault(
            "form",
            ApplicationDeleteForm(initial={"reason": person.retraction_reason}),
        )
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
            PendingToast.objects.create(
                recipient=user,
                level=PendingToast.Level.INFO,
                text=f"The organizers deleted your application to {self.tournament.name}.",
            )
        messages.success(request, f"Deleted the application of {name}.")
        return redirect(self.url("tournament:people"))


class PersonOrApplicationDeleteView(PersonDeleteView):
    """``people/<pk>/delete/``, Everyone's row Delete: a person the organizers added, or a
    declined one, is deleted plainly; an application goes to Delete application, the one way
    an application is deleted (marker included)."""

    def _application(self):
        if retractable(self.person):
            return redirect(self.url("tournament:application_delete", pk=self.person.pk))
        return None

    def get(self, request, *args, **kwargs):
        return self._application() or super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        return self._application() or super().post(request, *args, **kwargs)
