"""The plausibility review: a site admin reads the proposal and lets the region in or not."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views import View
from django.views.generic.edit import FormView

from core.concurrency import Stale, check_token, token_for
from regional import access, founding
from regional.forms.founding import ReviewForm
from regional.models import Member, Region
from regional.views.base import RegionMixin
from regional.views.founding import answers, with_tokens, write_if_current


class ReviewView(RegionMixin, FormView):
    need = access.ADMIN
    template_name = "regional/review.html"
    form_class = ReviewForm

    def get_initial(self):
        return {"token": token_for(self.region), "note": self.region.review_note}

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "region": self.region,
            "action": self.request.POST.get("action", ""),
        }

    def get_context_data(self, **kwargs):
        region = self.region
        return super().get_context_data(
            answers=answers(region),
            people=region.members.exclude(founder=Member.Founder.NO).select_related("user"),
            institutions=with_tokens(
                region.institutions.select_related("account", "letter_signed_by")
            ),
            teams=region.teams.select_related("institution", "mentor"),
            missing=region.missing_for_admission(),
            **kwargs,
        )

    def form_valid(self, form):
        cleaned = form.cleaned_data
        try:
            with transaction.atomic():
                region = Region.objects.select_for_update().get(pk=self.region.pk)
                check_token(region, cleaned["token"])
                told = founding.decide(
                    region,
                    self.request.user,
                    form.action,
                    note=cleaned["note"].strip(),
                    accredited_on=cleaned.get("accredited_on"),
                )
        except Stale as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)
        messages.success(self.request, f"The founders were told: {told}")
        return redirect("regional:region", slug=region.slug)


class InstitutionConfirmView(RegionMixin, View):
    need = access.ADMIN
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        institution = get_object_or_404(self.region.institutions, pk=kwargs["pk"])
        confirmed = write_if_current(
            request, institution, lambda row: founding.confirm_institution(row, request.user)
        )
        if confirmed:
            messages.success(request, f"Confirmed {institution.name}.")
        return redirect("regional:review", slug=self.region.slug)
