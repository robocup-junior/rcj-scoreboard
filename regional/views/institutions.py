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
from django.views.generic.edit import FormView

from core.concurrency import Stale, check_token, token_for
from core.storage import delete_storage_file_on_commit
from regional import access, founding, institutions, notices
from regional.forms.founding import profile_values
from regional.forms.institutions import SCAN_TYPES, InstitutionForm, LetterForm, ScanForm
from regional.models import Institution
from regional.views.base import AtomicPostMixin, OpenRegionMixin, RegionMixin, write_if_current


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
            institution.account = user
            institution.save()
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
    """The letter of intent, signed in the tool by the institution's account and nobody else."""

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
    """Serves the scan to insiders and the institution's account; the file has no other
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
