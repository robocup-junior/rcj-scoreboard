"""A volunteer's own "Your data" page (``core.people.consent``, issue #692)."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.archive import lock_tournament
from core.forms.consent import ConsentForm
from core.mixins import LoginRequiredVisibleMixin
from core.people.consent import consent_record, record_answers
from core.people.retract import retraction_refusal


class VolunteerDataView(LoginRequiredVisibleMixin, TemplateView):
    """``/t/<slug>/volunteer/data/``: the privacy notice the signed-in volunteer confirmed (and
    the newer one, if the text changed since), their two boxes, and what is recorded of both.
    They confirm the notice and change the boxes here.

    Whoever has a record here opens it, whatever the tournament's visibility: a rejected
    applicant of a private tournament can still see and withdraw their answers. It shows and
    changes only the caller's own record.

    An archived tournament is read-only with one exception, which this page makes: a box can
    still be withdrawn. Ticking one or confirming the notice is not taken there
    (``ConsentForm.withdraw_only``).
    """

    template_name = "people/volunteer_data.html"
    allow_when_archived = True

    def ensure_visible(self, request):
        user = request.user
        slug = self.kwargs.get("slug")
        if user.is_authenticated and user.person_records.filter(tournament__slug=slug).exists():
            return
        super().ensure_visible(request)

    def get_context_data(self, form=None, **kwargs):
        ctx = super().get_context_data(**kwargs)
        tournament = self.tournament
        person = tournament.people.filter(user=self.request.user).first()
        ctx["person"] = person
        if person is None:
            return ctx
        if form is None:
            form = ConsentForm(tournament=tournament, person=person)
            if tournament.is_archived:
                form.withdraw_only()
        ctx.update(
            form=form,
            consent=consent_record(person),
            can_retract=not tournament.is_archived
            and person.retraction_requested_at is None
            and retraction_refusal(person) is None,
        )
        return ctx

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            # The lock without its refusal: what an archived tournament takes is decided here.
            tournament = lock_tournament(self.tournament.pk, refuse_archived=False)
            person = tournament.people.filter(user=request.user).first()
            form = None
            refused = changed = False
            if person is not None:  # without an application there is nothing to answer for
                form = ConsentForm(request.POST, tournament=tournament, person=person)
                refused = tournament.is_archived and form.withdraw_only()
                # Disabled boxes are not an answer. Only a withdrawal can change an archive.
                if form.is_valid() and (not tournament.is_archived or form.has_changed()):
                    changed = record_answers(person, **form.consent_answers())
        if form is not None and form.errors:
            # Its one error: the notice changed while the page was open. The page comes back
            # with the new text and the choices as posted, and nothing is saved.
            return self.render_to_response(self.get_context_data(form=form))
        if refused:
            messages.error(
                request,
                f"{tournament.name} is archived: you can withdraw a choice, but not make a new "
                "one or confirm the notice.",
            )
        if changed:
            messages.success(request, "Saved your answers.")
        elif person is not None and not refused:
            messages.info(request, "Nothing changed.")
        return redirect("tournament:volunteer_data", slug=tournament.slug)
