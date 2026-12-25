"""A volunteer's own request for a bed (``core.people.accommodation``) and the files of its proof of
travel."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.concurrency import FORM_STALE, Stale, posted_token_matches
from core.forms.accommodation import VolunteerAccommodationForm, night_days
from core.mixins import LoginRequiredVisibleMixin
from core.people.accommodation import (
    State,
    confirm_side,
    has_proof,
    may_ask,
    night_words,
    prefilled_nights,
    request_of,
    request_token,
    save_request,
    withdraw,
)
from core.people.accommodation_models import ProofFile
from core.people.models import Person
from core.views.accommodation import PROVISIONAL_STATES, STATE_PILLS
from documents.file_serving import serve_file


class VolunteerAccommodationView(
    TournamentLockedPostMixin, LoginRequiredVisibleMixin, TemplateView
):
    """``volunteer/accommodation/``: the signed-in volunteer's request for a bed and their proof
    of travel. Someone who may not ask sees why."""

    template_name = "people/volunteer_accommodation.html"

    def person(self) -> Person | None:
        return (
            self.tournament.people.filter(user=self.request.user)
            .select_related("tournament")
            .first()
        )

    def get_context_data(self, *, person, form=None, **kwargs):
        bed = request_of(person) if person else None
        if form is None and may_ask(person):
            initial = {
                "need_bed": bed is not None,
                "nights": prefilled_nights(person),
                "token": request_token(person),
            }
            if bed is not None:
                initial.update(
                    nights=bed.nights,
                    note=bed.note,
                    arrival_at=bed.arrival_at,
                    departure_at=bed.departure_at,
                    proof_link=bed.proof_link,
                    proof_note=bed.proof_note,
                )
            form = VolunteerAccommodationForm(
                tournament=self.tournament, request=bed, initial=initial
            )
        pill = STATE_PILLS[bed.state] if bed else None
        if bed and bed.state in PROVISIONAL_STATES:
            pill = ("warn", "pending confirmation")
        kwargs.update(
            person=person,
            bed=bed,
            form=form,
            days=night_days(form["nights"]) if form else [],
            files=list(bed.files.all()) if bed else [],
            proof=bool(bed) and has_proof(bed),
            pill=pill,
            # While a change waits, confirmed_nights still holds the last final stay.
            confirmed=night_words(bed.confirmed_nights, long=True)
            if bed and bed.state == State.CONFIRMED and bed.confirmed_nights != bed.nights
            else "",
            asked=night_words(bed.nights, long=True) if bed else "",
            approved=person is not None and person.status == Person.Status.APPROVED,
        )
        return super().get_context_data(**kwargs)

    def get(self, request, *args, **kwargs):
        return self.render_to_response(self.get_context_data(person=self.person()))

    def locked_post(self, request, *args, **kwargs):
        person = self.person()
        back = redirect(self.url("tournament:volunteer_accommodation"))
        if not may_ask(person):
            messages.error(request, "You cannot ask for a bed at this tournament.")
            return back
        # Read the stored files under the tournament lock so two uploads cannot use one slot.
        bed = request_of(person)
        form = VolunteerAccommodationForm(
            request.POST, request.FILES, tournament=self.tournament, request=bed
        )
        if not posted_token_matches(request_token(person), request.POST):
            form.add_error(None, str(Stale(bed)) if bed else FORM_STALE)
            context = self.get_context_data(person=person, form=form, stale=True)
            return self.render_to_response(context, status=409)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(person=person, form=form))
        data = form.cleaned_data
        if not data["need_bed"]:
            if withdraw(person):
                messages.success(
                    request, "You need no bed: your request and its proof are deleted."
                )
            else:
                messages.info(request, 'Nothing saved. Tick "I need a bed" to ask for one.')
            return back
        bed, reopened = save_request(
            person,
            nights=data["nights"],
            note=data["note"],
            arrival_at=data["arrival_at"],
            departure_at=data["departure_at"],
            proof_link=data["proof_link"],
            proof_note=data["proof_note"],
            uploads=data["files"],
            remove=data["remove"],
        )
        messages.success(
            request,
            "Saved. It goes to the organizers again." if reopened else "Saved your request.",
        )
        if not has_proof(bed):
            messages.warning(
                request,
                "Your proof of travel is missing. The organizers see this when they confirm "
                "your bed.",
            )
        return back


class AccommodationFileView(LoginRequiredVisibleMixin, View):
    """``volunteer/accommodation/files/<file_pk>/``: one proof file, for the volunteer and the
    bed confirmers only (a 404 for everyone else); never a public media address."""

    def get(self, request, *args, **kwargs):
        stored = (
            ProofFile.objects.filter(
                pk=kwargs["file_pk"], request__person__tournament=self.tournament
            )
            .select_related("request__person")
            .first()
        )
        if stored is None:
            raise Http404
        own = stored.request.person.user_id == request.user.pk
        if not own and confirm_side(request.user, self.tournament, self.staff) is None:
            raise Http404
        try:
            file = stored.file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("The file is missing from storage.") from exc
        return serve_file(request, file, stored.file.name, stored.original_name)
