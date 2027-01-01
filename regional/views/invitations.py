"""The page a mailed invitation opens, and taking an invitation back."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.cache import never_cache

from core.web.nav import append_next
from regional import invitations
from regional.forms.invitations import AcceptForm
from regional.models import Member
from regional.models.invitation import KEPT_DAYS
from regional.views.base import OpenRegionMixin

#: What the accept page is for the person looking at it.
SIGN_IN = "sign_in"  # signed out: sign in or create an account with the invited address
ACCEPT = "accept"  # signed in with the invited address: the button that accepts
OTHER = "other"  # signed in with another address: refused, and told nothing else


@method_decorator(never_cache, name="dispatch")
class InvitationView(View):
    """Opened with the token of the mailed link, signed in or not.

    Every link that opens an invitation shows the same page to a signed-out visitor, whether
    or not the invited address has an account: the page looks no account up. The visitor
    signs in with the scoreboard's own sign-in, which also creates the account of an address
    that has none, and comes back here. Only the account of the invited address gets the
    button, and only a POST from it accepts: a mail scanner that opens links accepts nothing.
    An account of another address is refused and shown nothing of the invitation. A link
    that is unknown, used, taken back or older than ``KEPT_DAYS`` days gets one and the same
    page.
    """

    http_method_names = ["get", "post"]

    def dispatch(self, request, *args, **kwargs):
        source = request.POST if request.method == "POST" else request.GET
        self.token = source.get("token", "")
        self.invitation = invitations.by_token(self.token)
        if self.invitation is None:
            return self._invalid()
        if request.user.is_authenticated and not invitations.is_for(self.invitation, request.user):
            return render(
                request,
                "regional/invitation.html",
                {"state": OTHER, "refusal": invitations.NOT_YOURS},
                status=403,
            )
        return super().dispatch(request, *args, **kwargs)

    def _invalid(self):
        return render(
            self.request, "regional/invitation_invalid.html", {"days": KEPT_DAYS}, status=400
        )

    def _form(self, data=None) -> AcceptForm:
        user, region = self.request.user, self.invitation.region
        known = Member.objects.filter(region=region, user=user).exists()
        return AcceptForm(data, person=None if known else user)

    def _page(self, form=None, status=200):
        context = {"invitation": self.invitation, "token": self.token, "days": KEPT_DAYS}
        if self.request.user.is_authenticated:
            context.update(state=ACCEPT, form=form or self._form())
        else:
            here = f"{reverse('regional:invitation')}?token={self.token}"
            context.update(state=SIGN_IN, sign_in_url=append_next(reverse("accounts:login"), here))
        return render(self.request, "regional/invitation.html", context, status=status)

    def get(self, request, *args, **kwargs):
        return self._page()

    def post(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self._page()
        form = self._form(request.POST)
        if not form.is_valid():
            return self._page(form)
        invitation = self.invitation
        try:
            invitations.accept(invitation, request.user, profile=form.profile())
        except invitations.Refused as exc:
            # Taken back or accepted since the page was drawn: the page of a dead link.
            # Otherwise the rule on chair terms, which the invited person is told.
            if invitations.by_token(self.token) is None:
                return self._invalid()
            form.add_error(None, str(exc))
            return self._page(form, status=409)
        region = invitation.region
        if invitation.kind == invitations.INSTITUTION_ADMIN:
            messages.success(request, f"You now act for {invitation.institution.name}.")
            return redirect("regional:institution", slug=region.slug, pk=invitation.institution_id)
        messages.success(
            request, f"You are on the board of {region.name}: {invitation.seat_title}."
        )
        return redirect("regional:committee", slug=region.slug)


class TakeBackView(OpenRegionMixin, View):
    """Take an open invitation back: the person who sent it, a manager of the region, or an
    admin of the institution it invites to. Anybody else gets a 404."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        invitation = get_object_or_404(
            invitations.open_invitations().select_related("institution"),
            pk=kwargs["pk"],
            region=self.region,
        )
        if not invitations.may_take_back(invitation, request.user, self.standing):
            raise Http404
        if invitations.take_back(invitation):
            messages.success(
                request,
                f"Took the invitation to {invitation.email} back. Its link does not work any more.",
            )
        if invitation.kind == invitations.INSTITUTION_ADMIN:
            return redirect(
                "regional:institution", slug=self.region.slug, pk=invitation.institution_id
            )
        return redirect("regional:seat_add", slug=self.region.slug)
