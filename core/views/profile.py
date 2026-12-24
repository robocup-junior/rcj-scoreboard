"""``/profile/``: what a volunteer's new applications start with (``core.people.profile``), and
what each tournament has recorded of their privacy answers (``core.people.consent``)."""

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.views.generic.edit import FormView

from core.forms.consent import ConsentForm
from core.forms.profile import ProfileForm
from core.people.consent import consent_record
from core.people.profile import VolunteerProfile, profile_answers, profile_of, save_profile
from core.people.retract import retraction_refusal


def data_sections(request, posted=None) -> list[dict]:
    """ "Your data", one section per tournament the caller has a record at, the latest first.
    ``posted``: a tournament and its form that was not taken (``VolunteerDataView``)."""
    people = list(
        request.user.person_records.select_related("tournament", "privacy_notice").order_by(
            "-tournament__start_date", "tournament__name"
        )
    )
    sections = []
    for person in people:
        tournament = person.tournament
        failed = posted is not None and posted[0] == tournament
        if failed:
            form = posted[1]
        else:
            form = ConsentForm(
                tournament=tournament, person=person, auto_id=f"id_{tournament.slug}_%s"
            )
            if tournament.is_archived:
                form.withdraw_only()
        sections.append(
            {
                "tournament": tournament,
                "anchor": f"data-{tournament.slug}",
                "form": form,
                "folded": not failed,
                "consent": consent_record(person),
                "can_retract": not tournament.is_archived
                and person.retraction_requested_at is None
                and retraction_refusal(person) is None,
            }
        )
    return sections


class ProfileView(LoginRequiredMixin, FormView):
    template_name = "people/profile.html"
    form_class = ProfileForm

    def get_initial(self):
        user = self.request.user
        names = {"first_name": user.first_name, "last_name": user.last_name}
        return {**names, **profile_answers(user)}

    def get_context_data(self, posted=None, **kwargs):
        return super().get_context_data(
            sections=data_sections(self.request, posted),
            has_profile=profile_of(self.request.user) is not None,
            **kwargs,
        )

    def post(self, request, *args, **kwargs):
        if "delete" in request.POST:
            VolunteerProfile.objects.filter(user=request.user).delete()
            messages.success(request, _("Your profile answers are deleted."))
            return redirect("core:profile")
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        with transaction.atomic():
            save_profile(self.request.user, form.cleaned_data)
        messages.success(self.request, _("Your profile is saved."))
        return redirect("core:profile")
