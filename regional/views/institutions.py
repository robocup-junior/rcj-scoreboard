"""Institutions of a region: registering one, its letter of intent, and a site admin's
confirmation."""

from functools import cached_property
from pathlib import PurePath

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from core.concurrency import Stale, check_token, token_for
from core.storage import delete_storage_file_on_commit
from regional import access, founding, institutions, invitations, log, notices
from regional.forms.founding import profile_values
from regional.forms.institutions import (
    SCAN_TYPES,
    AskForm,
    InstitutionForm,
    InviteAdminForm,
    LetterForm,
    ScanForm,
)
from regional.models import Institution
from regional.views.base import AtomicPostMixin, OpenRegionMixin, RegionMixin, write_if_current
from regional.views.teams import with_confirm


class InstitutionAddView(OpenRegionMixin, FormView):
    template_name = "regional/institution_form.html"
    form_class = InstitutionForm

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "region": self.region,
            "person": None if self.standing.member else self.request.user,
        }

    def form_valid(self, form):
        user = self.request.user
        with transaction.atomic():
            institution = form.save(commit=False)
            institution.region = self.region
            institution.added_by = user
            institution.save()
            # Whoever registers an institution is its first admin.
            institutions.add_admin(institution, user)
            if self.standing.member is None:
                founding.ensure_member(self.region, user, profile_values(form.cleaned_data))
            notices.tell(
                founding.founder_users(self.region),
                f"{institution.name} was registered in {self.region.name}.",
                by=user,
            )
        messages.success(
            self.request,
            f"{institution.name} is registered. Sign its letter of intent now, or come back to "
            "it from the region's page.",
        )
        return redirect("regional:institution_letter", slug=self.region.slug, pk=institution.pk)


def with_admins(rows, user) -> list:
    """The institutions for a page: each with its ``admins`` and whether ``user`` ``acts`` for
    it."""
    rows = list(rows)
    for row in rows:
        row.admins = institutions.admins_of(row)
        row.acts = institutions.acts_for(row, user)
    return rows


class LetterSignView(AtomicPostMixin, FormView):
    """The letter of intent, signed in the tool by one of the institution's admins and nobody
    else. Signing again replaces the letter in force."""

    template_name = "regional/letter_form.html"
    form_class = LetterForm

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        self.institution = get_object_or_404(
            Institution.objects.select_related("region"),
            pk=kwargs["pk"],
            region__slug=kwargs["slug"],
        )
        if not institutions.acts_for(self.institution, request.user):
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "instance": self.institution}

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            region=self.institution.region, institution=self.institution, **kwargs
        )

    def form_valid(self, form):
        institution = form.save(commit=False)
        institutions.sign_letter(institution, self.request.user)
        notices.tell(
            founding.founder_users(institution.region),
            f"{institution.name} signed its letter of intent.",
            by=self.request.user,
        )
        messages.success(self.request, f"The letter of {institution.name} is signed.")
        return redirect("regional:region", slug=institution.region.slug)


class _InstitutionMixin(RegionMixin):
    @cached_property
    def institution(self) -> Institution:
        return get_object_or_404(self.region.institutions, pk=self.kwargs["pk"])


class LetterScanUploadView(_InstitutionMixin, FormView):
    need = access.MANAGER
    template_name = "regional/letter_upload.html"
    form_class = ScanForm

    def get_initial(self):
        return {"token": token_for(self.institution)}

    def get_context_data(self, **kwargs):
        return super().get_context_data(institution=self.institution, **kwargs)

    def form_valid(self, form):
        try:
            with transaction.atomic():
                current = Institution.objects.select_for_update().get(pk=self.institution.pk)
                check_token(current, form.cleaned_data["token"])
                delete_storage_file_on_commit(current.letter_scan, "letter scan")
                current.letter_scan = form.cleaned_data["scan"]
                current.letter_scan_by = self.request.user
                current.save()
        except Stale as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)
        messages.success(self.request, f"Uploaded the letter of {self.institution.name}.")
        return redirect("regional:region", slug=self.region.slug)


class LetterScanView(_InstitutionMixin, View):
    """Serves the scan to insiders and the institution's admins; the file has no other
    address a page links to."""

    need = access.PARTICIPANT
    http_method_names = ["get"]

    def get(self, request, *args, **kwargs):
        institution = self.institution
        allowed = self.standing.insider or institutions.acts_for(institution, request.user)
        if not allowed or not institution.letter_scan:
            raise Http404
        suffix = PurePath(institution.letter_scan.name).suffix.lower()
        response = FileResponse(
            institution.letter_scan.open("rb"),
            as_attachment=False,
            content_type=SCAN_TYPES.get(suffix, "application/octet-stream"),
        )
        response["X-Content-Type-Options"] = "nosniff"
        return response


class InstitutionConfirmView(RegionMixin, View):
    need = access.ADMIN
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        institution = get_object_or_404(self.region.institutions, pk=kwargs["pk"])
        confirmed = write_if_current(
            request, institution, lambda row: institutions.confirm_institution(row, request.user)
        )
        if confirmed:
            messages.success(request, f"Confirmed {institution.name}.")
        return redirect("regional:review", slug=self.region.slug)


class _OpenInstitutionMixin(OpenRegionMixin):
    """An institution's own page and the actions on it: any signed-in person opens them in a
    region that was not declined, and each view then checks what that person may do."""

    @cached_property
    def institution(self) -> Institution:
        found = get_object_or_404(
            institutions.with_admins(self.region.institutions.select_related("added_by")),
            pk=self.kwargs["pk"],
        )
        return with_admins([found], self.request.user)[0]

    def back(self):
        return redirect("regional:institution", slug=self.region.slug, pk=self.institution.pk)


class InstitutionView(_OpenInstitutionMixin, TemplateView):
    """The page of one institution. What it shows depends on who looks:

    * any signed-in person: its name, kind, country, whether it is claimed and confirmed, and
      the form to ask to act for it;
    * people of the region (``see_people``): its teams with their mentors, and who added it;
    * insiders of the region and the institution's admins (``see_admins``): the admins with
      their addresses, the open invitations and the letter of intent;
    * whoever answers requests (``requests`` is only then filled): the people who asked.

    Somebody who sent an invitation sees that one and can take it back.
    """

    template_name = "regional/institution.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        institution, user, standing = self.institution, self.request.user, self.standing
        see_admins = standing.insider or institution.acts
        rows = list(institution.admin_rows.all())
        own = next((row for row in rows if row.user_id == user.pk), None)
        sent = invitations.open_invitations().filter(institution=institution)
        if not see_admins:
            sent = sent.filter(invited_by=user)
        sent = list(sent.select_related("invited_by", "region", "institution"))
        for invitation in sent:
            invitation.may_take_back = invitations.may_take_back(invitation, user, standing)
        ctx.update(
            institution=institution,
            unclaimed=not institution.admins,
            see_people=standing.participant,
            see_admins=see_admins,
            see_letter=see_admins,
            # When the letter before this one was signed, from the log; None for a first letter.
            letter_replaced=log.letter_replaced(institution) if see_admins else None,
            admin_rows=[row for row in rows if row.state == institutions.YES] if see_admins else [],
            may_remove=institutions.may_remove(institution, user),
            # Set while the one admin left has to stay: the page offers no "Remove" then.
            last_admin_bar=institutions.removal_bar(institution, institution.admins[0])
            if len(institution.admins) == 1
            else "",
            invitations=sent,
            may_invite=institutions.may_invite(institution, user, manager=standing.manager),
            invite_form=InviteAdminForm(),
            may_ask=own is None,
            asked=own is not None and own.state == institutions.ASKED,
            ask_form=AskForm(),
            requests=list(institutions.requests_for(institution))
            if institutions.may_decide(institution, user)
            else [],
        )
        if standing.participant:
            teams = with_confirm(institution.teams.select_related("mentor", "institution"), user)
            ctx["teams"] = teams
            ctx["to_confirm"] = [
                team for team in teams if team.may_confirm and not team.confirmed_at
            ]
        return ctx


class InstitutionAskView(_OpenInstitutionMixin, View):
    """A signed-in person asks to act for the institution."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        form = AskForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Write who you are at the institution, then ask again.")
        elif institutions.ask(self.institution, request.user, form.cleaned_data["message"]):
            messages.success(
                request,
                f"You asked to act for {self.institution.name}. The site tells you when "
                "the request is answered.",
            )
        else:
            messages.info(request, "You already act for this institution or have asked to.")
        return self.back()


class InstitutionRequestView(_OpenInstitutionMixin, View):
    """An admin of the institution, or a site admin while it has none, accepts or declines
    a request to act for it. Anybody else gets a 404."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        institution = self.institution
        action = request.POST.get("action")
        if not institutions.may_decide(institution, request.user) or action not in (
            "accept",
            "decline",
        ):
            raise Http404
        answered = institutions.decide(
            institution, kwargs["row"], request.user, accept=action == "accept"
        )
        if not answered:
            messages.info(request, "That request was answered already. Nothing was changed.")
        elif action == "accept":
            messages.success(request, f"Accepted. The person now acts for {institution.name}.")
        else:
            messages.success(request, "Declined the request.")
        return self.back()


class InstitutionAdminRemoveView(_OpenInstitutionMixin, View):
    """An admin removes an admin of the institution or steps down; a site admin removes any.
    The last one stays while teams wait for confirmation or a letter is in force."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        institution = self.institution
        if not institutions.may_remove(institution, request.user):
            raise Http404
        bar = institutions.remove_admin(institution, kwargs["row"], request.user)
        if bar:
            messages.error(request, bar)
        else:
            messages.success(request, f"Removed an institution admin of {institution.name}.")
        return self.back()


class InstitutionInviteView(_OpenInstitutionMixin, View):
    """Invite a person by e-mail to act for the institution. The answer is the same for an
    address with and without an account."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        institution = self.institution
        if not institutions.may_invite(institution, request.user, manager=self.standing.manager):
            raise Http404
        form = InviteAdminForm(request.POST)
        if not form.is_valid():
            messages.error(request, "Enter a valid e-mail address.")
            return self.back()
        email = invitations.normalise(form.cleaned_data["email"])
        try:
            invitations.invite(
                self.region,
                request.user,
                email,
                invitations.INSTITUTION_ADMIN,
                institution=institution,
            )
        except invitations.Refused as exc:
            messages.error(request, str(exc))
        else:
            messages.success(
                request,
                f"An invitation went to {email}. The person acts for {institution.name} "
                "when they have accepted.",
            )
        return self.back()
