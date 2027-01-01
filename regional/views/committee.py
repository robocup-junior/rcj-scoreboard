"""A region's board and the members invited to it by hand."""

import datetime

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from regional import access, invitations, leagues
from regional.bylaws import template
from regional.forms.committee import SeatInviteForm
from regional.models import Member, Region, Seat
from regional.views.base import RegionMixin


def _by_branch(seats) -> list[tuple[str, list[Seat]]]:
    return [
        (name, found)
        for branch, name in leagues.BRANCH_NAMES.items()
        if (found := [seat for seat in seats if seat.branch == branch])
    ]


def founders(region: Region) -> list[Member]:
    return list(
        region.members.filter(founder=Member.Founder.YES).select_related("user__regional_profile")
    )


class CommitteeView(RegionMixin, TemplateView):
    need = access.PUBLIC
    template_name = "regional/committee.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        today = timezone.localdate()
        seats = list(self.region.seats.select_related("member__user__regional_profile", "election"))
        current = [seat for seat in seats if seat.is_current(today)]
        ctx["branches"] = _by_branch(current)
        ctx["upcoming"] = [seat for seat in seats if seat.starts_on > today]
        ctx["ended"] = [seat for seat in seats if seat.last_day < today]
        ctx["has_seats"] = bool(seats)
        # Before the first seat the founders act as the board; only people of the region see it.
        ctx["founders"] = founders(self.region) if not seats and self.standing.participant else []
        ctx["show_contact"] = self.standing.insider
        return ctx


class SeatAddView(RegionMixin, FormView):
    """A founder or chair invites a person by e-mail to a seat on the board. The seat is
    created when the person accepts (``regional.invitations.accept``); until then the
    invitation is listed here and can be taken back. The page answers the same for an
    address with and without an account."""

    need = access.MANAGER
    template_name = "regional/seat_form.html"
    form_class = SeatInviteForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "region": self.region}

    def get_context_data(self, **kwargs):
        settings, _ = template.in_force(self.region)
        pending = invitations.open_invitations().filter(
            region=self.region, kind=invitations.BOARD_SEAT
        )
        return super().get_context_data(
            rep_term_years=settings["rep_term_years"], invitations=list(pending), **kwargs
        )

    def form_valid(self, form):
        email = invitations.normalise(form.cleaned_data["email"])
        try:
            invitations.invite(
                self.region, self.request.user, email, invitations.BOARD_SEAT, seat=form.seat()
            )
        except invitations.Refused as exc:
            form.add_error(None, str(exc))
            return self.form_invalid(form)
        messages.success(
            self.request,
            f"An invitation went to {email}. The seat shows on the board when the person "
            "has accepted.",
        )
        return redirect("regional:seat_add", slug=self.region.slug)


class SeatEndView(RegionMixin, View):
    """Ends the term of a board member entered by hand: yesterday was its last day, so the
    person is off the board at once. A term that has not started is removed, so it never
    starts. Elected seats end with their term or with the next election, never here.

    The form says which of the two the manager confirmed (``action``). A term can start
    between drawing the page and the click, and "Remove" must not then end a running term."""

    need = access.MANAGER
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        seat = get_object_or_404(
            Seat.objects.select_related("member__user"), pk=kwargs["pk"], region=self.region
        )
        if not seat.by_hand:
            raise Http404
        action = request.POST.get("action")
        today = timezone.localdate()
        name = seat.member.name
        if action == "remove" and seat.starts_on > today:
            seat.delete()
            messages.success(
                request, f"Removed the term of {name} ({seat.title}) before it started."
            )
        elif action == "remove":
            messages.error(
                request,
                f"The term of {name} has started, so it was not removed. End the term instead.",
            )
        elif action == "end" and seat.is_current(today):
            seat.left_on = today - datetime.timedelta(days=1)
            seat.save(update_fields=["left_on"])
            messages.success(request, f"Ended the term of {name} ({seat.title}).")
        else:
            messages.info(request, f"The term of {name} is not running. Nothing was changed.")
        return redirect("regional:committee", slug=self.region.slug)
