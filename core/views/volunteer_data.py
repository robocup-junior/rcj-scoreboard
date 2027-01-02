"""A volunteer's own "Your data" answers (``core.people.consent``, issue #692)."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views.generic import View

from core.archive import lock_tournament
from core.forms.consent import ConsentForm
from core.forms.profile import ProfileForm
from core.mixins import OwnRecordVisibleMixin
from core.people.consent import record_answers
from core.teams.contact_retention import flag_kept_data
from core.views.profile import ProfileView


def data_url(tournament) -> str:
    return f"{reverse('core:profile')}#data-{tournament.slug}"


class VolunteerDataView(OwnRecordVisibleMixin, View):
    """``/t/<slug>/volunteer/data/``: takes the answers of one tournament's section of "Your data"
    on the profile page (``core.views.profile``), and leads there.

    Whoever has a record here is taken, whatever the tournament's visibility: a rejected
    applicant of a private tournament can still see and withdraw their answers. It changes only
    the caller's own record.

    An archived tournament is read-only with one exception, which this view makes: a box can
    still be withdrawn. Ticking one or confirming the notice is not taken there
    (``ConsentForm.withdraw_only``).
    """

    allow_when_archived = True

    def get(self, request, *args, **kwargs):
        return redirect(data_url(self.tournament))

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            # The lock without its refusal: what an archived tournament takes is decided here.
            tournament = lock_tournament(self.tournament.pk, refuse_archived=False)
            person = tournament.people.filter(user=request.user).first()
            form = None
            refused = changed = False
            if person is not None:  # without an application there is nothing to answer for
                form = ConsentForm(
                    request.POST,
                    tournament=tournament,
                    person=person,
                    auto_id=f"id_{tournament.slug}_%s",
                )
                refused = tournament.is_archived and form.withdraw_only()
                # Disabled boxes are not an answer. Only a withdrawal can change an archive.
                if form.is_valid() and (not tournament.is_archived or form.has_changed()):
                    changed = record_answers(person, **form.consent_answers())
                    if changed:  # a withdrawal can leave an archive with data to delete
                        flag_kept_data(tournament)
        if form is not None and form.errors:
            # Its one error: the notice changed while the page was open. The page comes back
            # with the new text and the choices as posted, and nothing is saved.
            page = ProfileView()
            page.setup(request)
            untouched = ProfileForm(initial=page.get_initial())
            return page.render_to_response(
                page.get_context_data(form=untouched, posted=(tournament, form))
            )
        if refused:
            messages.error(
                request,
                _(
                    "%(tournament)s is archived: you can withdraw a choice, but not make a new "
                    "one or confirm the notice.",
                )
                % {"tournament": tournament.name},
            )
        if changed:
            messages.success(request, _("Saved your answers."))
        elif person is not None and not refused:
            messages.info(request, _("Nothing changed."))
        return redirect(data_url(tournament))
