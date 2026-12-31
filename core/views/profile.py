"""``/profile/``: what a volunteer's new applications start with (``core.people.profile``), the
phones their RefMate app is signed in on (``core.app_api.devices``), and what each tournament has
recorded of their privacy answers (``core.people.consent``)."""

from django.contrib import messages
from django.contrib.auth import logout
from django.contrib.auth.mixins import LoginRequiredMixin
from django.db import transaction
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views import View
from django.views.generic.edit import FormView

from core.app_api import devices
from core.forms.consent import ConsentForm
from core.forms.profile import ProfileForm
from core.people.consent import consent_record
from core.people.profile import VolunteerProfile, lock_account, save_profile
from core.people.retract import retraction_refusal
from core.scopes import tournaments_visible_to


def data_sections(request, posted=None) -> list[dict]:
    """ "Your data", one section per tournament the caller has a record at, the latest first.
    ``posted``: a tournament and its form that was not taken (``VolunteerDataView``)."""
    people = list(
        request.user.person_records.select_related("tournament", "privacy_notice").order_by(
            "-tournament__start_date", "tournament__name"
        )
    )
    visible = set(
        tournaments_visible_to(request.user, request)
        .filter(pk__in=[person.tournament_id for person in people])
        .values_list("pk", flat=True)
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
                # A declined applicant of a private tournament no longer sees its pages.
                "opens_application": not tournament.is_archived and tournament.pk in visible,
                "consent": consent_record(person),
                "can_retract": not tournament.is_archived
                and person.retraction_requested_at is None
                and retraction_refusal(person) is None,
            }
        )
    return sections


#: Shown in the card with the phones, where the page is after the button there.
PHONE_NOTES = {
    "signed-out": gettext_lazy("The app is signed out on that phone."),
    "several": gettext_lazy(
        "The app is signed out on that phone and on your other phones without notifications."
    ),
    "gone": gettext_lazy("That phone was already signed out."),
}


class ProfileView(LoginRequiredMixin, FormView):
    template_name = "people/profile.html"
    form_class = ProfileForm

    def get_initial(self):
        return ProfileForm.initial_for(self.request.user)

    def get_context_data(self, posted=None, **kwargs):
        return super().get_context_data(
            sections=data_sections(self.request, posted),
            has_profile=VolunteerProfile.objects.filter(user=self.request.user).exists(),
            app_devices=devices.listed(self.request.user).order_by("-last_seen_at", "-pk"),
            phone_note=PHONE_NOTES.get(self.request.GET.get("phone")),
            **kwargs,
        )

    def post(self, request, *args, **kwargs):
        if "delete" not in request.POST:
            return super().post(request, *args, **kwargs)
        return self._write(
            self.get_form(),
            lambda user: VolunteerProfile.objects.filter(user=user).delete(),
            _("Your profile answers are deleted."),
        )

    def form_valid(self, form):
        return self._write(
            form,
            lambda user: save_profile(user, form.cleaned_data),
            _("Your profile is saved."),
        )

    def _write(self, form, write, done):
        """``write`` the locked account, unless its profile changed since the page was opened."""
        with transaction.atomic():
            user = lock_account(self.request.user)
            if not form.check_profile(user):
                return self.render_to_response(self.get_context_data(form=form), status=409)
            write(user)
        messages.success(self.request, done)
        return redirect("core:profile")


class DeviceSignOutView(LoginRequiredMixin, View):
    """Sign out one of the caller's own phones that is lost.

    It carries no token of ``core.concurrency``: nothing is typed, and a phone that was signed
    out meanwhile is as the caller wants it. Somebody else's phone gets the same answer."""

    http_method_names = ["post"]

    def post(self, request, pk):
        if devices.made_in(request.user, pk, request.session.session_key):
            logout(request)  # the phone in their hand
            return redirect("core:profile")
        done = devices.sign_out_phone(request.user, pk, request.session.session_key)
        query = "?phone=" + ("gone" if not done else "signed-out" if done == 1 else "several")
        return redirect(reverse("core:profile") + query + "#app-devices")
