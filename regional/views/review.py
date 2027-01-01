"""The check: a site admin reads the proposal and marks the region as checked, overrules a
check that fails with a written reason, or declines the region."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.views.generic.edit import FormView

from core.concurrency import Stale, check_token, token_for
from regional import access, founding, institutions
from regional.forms.founding import ReviewForm
from regional.models import Member, Region
from regional.views.base import RegionMixin, with_tokens
from regional.views.founding import answers
from regional.views.institutions import with_admins
from regional.views.teams import with_confirm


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
            people=founding.with_backing(
                region,
                region.members.exclude(founder=Member.Founder.NO).select_related(
                    "user__regional_profile"
                ),
            ),
            listing=founding.listing_note(region),
            institutions=with_tokens(
                with_admins(
                    institutions.with_admins(
                        region.institutions.select_related("letter_signed_by")
                    ),
                    self.request.user,
                )
            ),
            teams=with_confirm(
                region.teams.select_related("institution", "mentor"), self.request.user
            ),
            missing=founding.missing_for_check(region),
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
                    reason=cleaned.get("reason", "").strip(),
                    accredited_on=cleaned.get("accredited_on"),
                )
        except Stale as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)
        messages.success(self.request, f"The founders were told: {told}")
        return redirect("regional:region", slug=region.slug)
