"""The volunteer form: a signed-in visitor applies to volunteer at a public tournament.

The application is the visitor's ``Person`` with status ``applied``; the form page doubles as
its status page. A join link opens the same form (``core.views.join``), and both send it through
:func:`core.people.submit.submit_application`. Deciding it is the Volunteer applications page
(``core.views.applications``), through :func:`core.people.approval.decide`.
"""

from functools import cached_property

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic.edit import FormView

from core.archive import lock_tournament
from core.forms.join import ApplicationForm, wish_choices
from core.forms.person_fields import NOTICE_FIELD, availability_initial
from core.forms.referee_card import card_initial
from core.mixins import LoginRequiredVisibleMixin
from core.models import PendingToast
from core.people.applications import (
    WAITING,
    applicant_person,
    applications_closed,
)
from core.people.approval import Rejected, decision_toast_text
from core.people.availability import day_picks
from core.people.consent import earlier_answers
from core.people.drafts import draft_for, save_draft
from core.people.models import Person
from core.people.retract import can_retract, retractable
from core.people.slot_manager import slot_manager_url
from core.people.submit import State, submit_application
from core.people.wishes import wished_roles
from core.ratelimit import submit_budget_spent
from core.views.join import qr_svg, warn_kept_days
from documents.review_offers import offer_counts


def volunteer_link(request, tournament) -> dict | None:
    """Template context for the volunteer form URL and its QR code; None while it is closed."""
    if not tournament.accepts_volunteer_requests:
        return None
    url = request.build_absolute_uri(
        reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})
    )
    return {"url": url, "qr_svg": qr_svg(url, title="QR code for the volunteer form link")}


class VolunteerFormView(LoginRequiredVisibleMixin, FormView):
    """``/t/<slug>/volunteer/``: the volunteer form, or the status of the caller's application."""

    template_name = "people/volunteer_form.html"
    form_class = ApplicationForm
    # An archived tournament takes no requests: the page itself answers "closed" (and a
    # request racing the archive is refused under the tournament lock by ``submit_application``).
    allow_when_archived = True

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible()  # first: a missing slug must answer like a private one
        if self.tournament.uses_slot_manager:
            # Volunteers apply in the slot manager: this page points there, for everyone.
            return self._render(slot_manager=True, slot_manager_url=slot_manager_url())
        # Closed reads the same for everyone, so a stale printed QR code says so before
        # the sign-in round trip through the visitor's inbox.
        if not request.user.is_authenticated and not self.tournament.accepts_volunteer_requests:
            return self._render(status=404, closed=True)
        return super().dispatch(request, *args, **kwargs)

    @cached_property
    def person(self) -> Person | None:
        """The caller's person here: their application, whatever its status."""
        if not self.request.user.is_authenticated:
            return None
        return self.tournament.people.filter(user=self.request.user).first()

    @cached_property
    def applicant(self) -> Person | None:
        """The person this application updates: the caller's own, else one an organizer added
        by hand with their e-mail (``applicant_person``)."""
        if not self.request.user.is_authenticated:
            return None
        return self.person or applicant_person(self.tournament, self.request.user)

    @cached_property
    def referee(self):
        """The caller's referee add-on here (of their approved person), or None."""
        if not self.request.user.is_authenticated:
            return None
        return self.tournament.referees.filter(
            person__user=self.request.user, person__status=Person.Status.APPROVED
        ).first()

    @cached_property
    def as_referee(self) -> bool:
        """Approved as a referee: they offered to, and their referee add-on is active (a decider
        may approve someone who offered without making them a referee)."""
        person, referee = self.person, self.referee
        return bool(person and person.offers_to_referee and referee and referee.active)

    def _status_response(self):
        """The response for a caller who cannot send a request now, else None. An approved
        volunteer may while requests are open: they send the form again to change anything in
        it; when they are closed they still get their application page, with Retract application."""
        tournament, person = self.tournament, self.person
        status = person.status if person is not None else None
        if status in WAITING:
            return self._render(volunteer_request=person)
        if status == Person.Status.APPROVED:
            if tournament.accepts_volunteer_requests or self.referee is not None:
                return None
            if not tournament.is_public or tournament.is_archived:
                # A private or archived tournament takes no requests: someone who already has a
                # role there gets the same closed 404 as every other signed-in caller.
                return self._render(status=404, closed=True, approved_request=None)
            # Requests are closed: they still see their application and can retract it, but the
            # form is not offered (a post lands here too and changes nothing).
            return self._render(closed=True)
        if not tournament.accepts_volunteer_requests:
            return self._render(status=404, closed=True)
        if status == Person.Status.DECLINED:
            # Not accepted: the form is not offered, and a post changes nothing (Rejected).
            return self._render(denied_request=person)
        if self.staff.has_role and person is None:
            # Someone who holds a role without a person here (a host or admin seat) has
            # no use for "Request to volunteer" (the button is hidden for them), so a typed or
            # bookmarked URL says so too.
            messages.info(self.request, "You already have a role in this tournament.")
            return redirect("tournament:dashboard", slug=tournament.slug)
        return None

    def _render(self, *, status=200, **context):
        return self.render_to_response(self.get_context_data(form=None, **context), status=status)

    def get(self, request, *args, **kwargs):
        response = self._status_response()
        if response is not None:
            return response
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        response = self._status_response()
        if response is not None:
            return response
        if "save_draft" in request.POST:
            return self._save_draft(request)
        if submit_budget_spent(request):
            return self._render(status=429, rate_limited=True)
        return super().post(request, *args, **kwargs)

    def _save_draft(self, request):
        """Keep what a new applicant typed so far, as typed, to finish later. Someone whose
        application is already here has none: they send their changes."""
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk)
            saved = not tournament.people.filter(user=request.user).exists()
            if saved:
                save_draft(tournament, request.user, _draft_data(self.get_form()))
        if saved:
            messages.success(request, "Draft saved.")
        return redirect("tournament:volunteer_form", slug=self.tournament.slug)

    def get_initial(self):
        user, tournament, person = self.request.user, self.tournament, self.person
        if person is not None and person.status not in WAITING:
            return self._last_sent(person)
        initial = ApplicationForm.start_values(tournament, user, self.applicant)
        if person is not None:
            return initial
        # A new applicant picks up where their saved draft left off, and else ticks the two
        # boxes as they did at their last tournament.
        draft = draft_for(tournament, user)
        if draft is not None:
            return {**initial, **draft.data}
        if self.applicant is not None:
            return initial
        return {**initial, **earlier_answers(user, tournament)}

    def _last_sent(self, person) -> dict:
        """Asking again (after a decline, or changing an approved application) starts from what
        they sent last time."""
        return {
            **ApplicationForm.start_values(self.tournament, person, person),
            "wish_roles": wished_roles(person, wish_choices(self.tournament)),
            **{name: getattr(person, name) for name in Person.DETAILS},
            **availability_initial(day_picks(person)),
            **card_initial(person),
            **{f"review_{pk}": count for pk, count in offer_counts(person).items()},
        }

    def get_form_kwargs(self):
        kwargs = {**super().get_form_kwargs(), "tournament": self.tournament}
        return {**kwargs, "person": self.applicant}

    def get_context_data(self, **kwargs):
        person = self.person
        kwargs.setdefault("can_save_draft", person is None)
        kwargs.setdefault("past_closing", applications_closed(self.tournament))
        if person is None and self.request.user.is_authenticated:
            kwargs.setdefault("draft", draft_for(self.tournament, self.request.user))
        if person is not None and person.status == Person.Status.DECLINED:
            kwargs.setdefault("denied_request", person)
        if person is not None and person.status == Person.Status.APPROVED:
            kwargs.setdefault("approved_request", person)
        shown = (
            kwargs.get("denied_request")
            or kwargs.get("approved_request")
            or kwargs.get("volunteer_request")
        )
        if kwargs.get("volunteer_request") is not None:
            waiting = kwargs["volunteer_request"]
            kwargs["wishes"] = [
                {"role_name": wish["role_name"], "league": waiting.wished_league(wish)}
                for wish in waiting.wishes
            ]
        if shown is not None and shown.status not in WAITING:
            self._consume_decision_toast(shown)
        kwargs.setdefault("as_referee", self.as_referee)
        if person is not None and retractable(person):
            kwargs.setdefault("can_retract", can_retract(person))
            kwargs.setdefault("retract_offered", True)
            kwargs.setdefault("retract_person", person)
        return super().get_context_data(**kwargs)

    def _consume_decision_toast(self, person):
        """Mark the decision's undelivered toast delivered: this page already says it."""
        PendingToast.objects.filter(
            recipient=self.request.user,
            delivered_at__isnull=True,
            text=decision_toast_text(self.tournament, person.status, referee=self.as_referee),
        ).update(delivered_at=timezone.now())

    def form_valid(self, form):
        tournament = self.tournament
        try:
            sent = submit_application(tournament, self.request.user, form)
        except Rejected as exc:
            messages.error(self.request, str(exc))
            return redirect("tournament:volunteer_form", slug=tournament.slug)
        if sent.state is State.STALE:
            return self.render_to_response(self.get_context_data(form=form), status=409)
        if sent.state is State.UPDATED:
            # Already approved: they stay so with their roles; changed wishes wait for a decider
            # on their page.
            messages.info(
                self.request,
                f"You are already a volunteer at {tournament.name}. Your details were updated.",
            )
            warn_kept_days(self.request, sent.days_kept)
            return redirect("tournament:dashboard", slug=tournament.slug)
        if sent.state is State.SENT:
            messages.success(
                self.request,
                "Request sent. The organizers will review it, and you will get an email once they decide.",
            )
        return redirect("tournament:volunteer_form", slug=tournament.slug)


def _draft_data(form) -> dict:
    """What was typed into the bound ``form``, field by field, as plain JSON: not validated.
    Without the tick under the privacy notice: it is asked when the application is sent."""
    typed = {
        name: field.widget.value_from_datadict(form.data, form.files, form.add_prefix(name))
        for name, field in form.fields.items()
        if name != NOTICE_FIELD
    }
    return {name: value for name, value in typed.items() if value is not None}
