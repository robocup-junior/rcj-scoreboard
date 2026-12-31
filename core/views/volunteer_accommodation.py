"""``volunteer/accommodation/``: the accommodation form an accepted volunteer answers once the
organizers opened it for them (``core.people.accommodation``)."""

from django.contrib import messages
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.views.generic import TemplateView

from core.forms.accommodation import VolunteerAccommodationForm
from core.mail.volunteer_texts import send_now
from core.mixins import LoginRequiredVisibleMixin, TournamentLockedPostMixin
from core.people.accommodation import (
    awaits_registration,
    may_answer,
    night_words,
    offered_words,
    request_of,
    save_answer,
)
from core.people.accommodation_models import AccommodationRequest
from core.people.approval import VOLUNTEER, Refused
from core.people.registration import offered as registration_offered
from core.people.withdraw import withdraw
from core.views.accommodation import OWN_PILLS

Answer = AccommodationRequest.Answer


class VolunteerAccommodationView(
    TournamentLockedPostMixin, LoginRequiredVisibleMixin, TemplateView
):
    """The form while it can be changed, else what was decided."""

    template_name = "people/accommodation_form.html"

    @property
    def person(self):
        return self.tournament.people.filter(user=self.request.user).first()

    def back(self):
        return redirect(f"{self.url('tournament:volunteer_form')}#accommodation")

    def get(self, request, *args, **kwargs):
        person = self.person
        bed = request_of(person) if person is not None else None
        if bed is None:
            messages.info(request, _("There is no accommodation form for you to fill in."))
            return redirect("tournament:volunteer_form", slug=self.tournament.slug)
        return self._show(person, bed)

    def _show(self, person, bed, form=None, *, status=200):
        answers = may_answer(person)
        if form is None and answers:
            form = VolunteerAccommodationForm.starting(self.tournament, person, bed)
        context = self.get_context_data(
            person=person,
            bed=bed,
            form=form if answers else None,
            pill=OWN_PILLS[bed.state],
            awaits_registration=awaits_registration(person),
            international=registration_offered(self.tournament),
            files=list(bed.files.all()),
            offered=offered_words(self.tournament),
            confirmed=night_words(bed.confirmed_nights, long=True),
        )
        return self.render_to_response(context, status=status)

    def locked_post(self, request, *args, **kwargs):
        person = self.person
        if not may_answer(person):
            messages.error(request, _("You can't change this form now. Write to the organizers."))
            return self.back()
        bed = request_of(person)
        form = VolunteerAccommodationForm(
            request.POST, request.FILES, tournament=self.tournament, request=bed
        )
        if not form.check_bed(person):
            return self._show(person, bed, form, status=409)
        if not form.is_valid():
            return self._show(person, bed, form)
        data = form.cleaned_data
        if data["answer"] == Answer.NOT_COMING:
            try:
                mail = withdraw(person, seat=VOLUNTEER, actor=request.user)
            except Refused as exc:
                messages.error(request, str(exc))
                return self.back()
            send_now(mail)
            messages.success(request, _("You have withdrawn. Thank you for telling us."))
            return redirect("tournament:volunteer_form", slug=self.tournament.slug)
        save_answer(person, data, uploads=data["files"], remove=data["remove"])
        if data["answer"] != Answer.NEEDED:
            said = _("Thank you. You need no bed from us.")
        elif awaits_registration(person):
            said = _(
                "Thank you. Your Cvent registration must be complete before we can confirm your "
                "bed. We will write to you once it is confirmed."
            )
        else:
            said = _("Thank you. The organizers will write to you once your bed is confirmed.")
        messages.success(request, said)
        return self.back()
