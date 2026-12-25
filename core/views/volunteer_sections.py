"""The addresses of the volunteer page's sections (``core.views.volunteer_form``): opened, each
leads to its section; posted to, one saves its section and shows the page again."""

from django.contrib import messages
from django.shortcuts import redirect
from django.utils.translation import gettext as _

from core.archive_views import TournamentLockedPostMixin
from core.forms.accommodation import VolunteerAccommodationForm
from core.forms.travel import TRAVEL_TIMES
from core.people.accommodation import has_proof, may_ask, request_of, save_request, withdraw
from core.people.updates import application_parts, record_change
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


class VolunteerAccommodationView(TournamentLockedPostMixin, VolunteerSectionView):
    """``volunteer/accommodation/``: an accepted volunteer saves their request for a bed, their
    journey and their proof of travel."""

    section = "accommodation"

    def locked_post(self, request, *args, **kwargs):
        self.__dict__.pop("person", None)  # read again under the lock
        person = self.person
        if not may_ask(person):
            messages.error(request, _("You cannot ask for a bed at this tournament."))
            return self.back()
        # Read the stored files under the tournament lock so two uploads cannot use one slot.
        bed = request_of(person)
        form = VolunteerAccommodationForm(
            request.POST, request.FILES, tournament=self.tournament, request=bed
        )
        if not form.check_bed(person):
            self.bed_form = form
            return self.show(409)
        if not form.is_valid():
            self.bed_form = form
            return self.show()
        before = application_parts(person)
        data = form.cleaned_data
        for name in TRAVEL_TIMES:
            setattr(person, name, data[name])
        person.save(update_fields=TRAVEL_TIMES)
        if not data["need_bed"]:
            withdrawn = withdraw(person)
            record_change(person, before)
            if withdrawn:
                messages.success(
                    request, _("You need no bed: your request and its proof are deleted.")
                )
            else:
                messages.success(request, _("Saved. You asked for no bed."))
            return self.back()
        bed, reopened = save_request(
            person,
            nights=data["nights"],
            note=data["note"],
            proof_link=data["proof_link"],
            proof_note=data["proof_note"],
            uploads=data["files"],
            remove=data["remove"],
        )
        record_change(person, before)
        messages.success(
            request,
            _("Saved. It goes to the organizers again.") if reopened else _("Saved your request."),
        )
        if not has_proof(bed):
            messages.warning(
                request,
                _(
                    "Your proof of travel is missing. The organizers see this when they confirm "
                    "your bed."
                ),
            )
        return self.back()
