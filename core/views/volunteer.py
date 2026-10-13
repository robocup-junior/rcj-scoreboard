"""Volunteer requests: a signed-in visitor asks to volunteer at a public tournament.

The request page doubles as its status page. Refereeing is the only volunteer
role so far (#189 tracks others), so the form asks what the join link's does.
"""

from functools import cached_property

from django import forms
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.shortcuts import redirect
from django.views.generic.edit import FormView
from django_ratelimit.core import is_ratelimited

from core.mixins import LoginRequiredVisibleMixin
from core.models import VolunteerRequest
from core.views.join import JoinForm, notify_hosts

SUBMIT_RATE = "10/h"
_RATELIMIT_GROUP = "core.volunteer.submit"


class VolunteerRequestForm(JoinForm):
    note = forms.CharField(
        label="Note to the hosts",
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Optional, e.g. your refereeing experience or when you can help.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if "leagues" in self.fields:
            self.fields["leagues"].label = "Preferred leagues"
            self.fields["leagues"].help_text = "The leagues you would like to referee."


class VolunteerRequestView(LoginRequiredVisibleMixin, FormView):
    """``/t/<slug>/volunteer/``: the request form, or the status of the caller's request."""

    template_name = "volunteer/request.html"
    form_class = VolunteerRequestForm

    @cached_property
    def latest_request(self) -> VolunteerRequest | None:
        return self.tournament.volunteer_requests.filter(user=self.request.user).first()

    def _status_response(self):
        """The response for a caller who cannot send a request now, else None."""
        tournament, latest = self.tournament, self.latest_request
        if tournament.referees.filter(user=self.request.user).exists():
            if latest is not None and latest.status == VolunteerRequest.Status.APPROVED:
                return self._render(volunteer_request=latest)
            messages.info(self.request, f"You are already a referee in {tournament.name}.")
            return redirect("tournament:my_matches", slug=tournament.slug)
        if latest is not None and latest.status == VolunteerRequest.Status.PENDING:
            return self._render(volunteer_request=latest)
        if not tournament.accepts_volunteer_requests:
            return self._render(status=404, closed=True)
        return None

    def _render(self, *, status=200, **context):
        return self.render_to_response(self.get_context_data(form=None, **context), status=status)

    def get(self, request, *args, **kwargs):
        response = self._status_response()
        if response is not None:
            return response
        return super().get(request, *args, **kwargs)

    def post(self, request, *args, **kwargs):
        response = self._status_response()
        if response is not None:
            return response
        if is_ratelimited(
            request,
            group=_RATELIMIT_GROUP,
            key="user",
            rate=SUBMIT_RATE,
            method="POST",
            increment=True,
        ):
            return self._render(status=429, rate_limited=True)
        return super().post(request, *args, **kwargs)

    def get_initial(self):
        user = self.request.user
        return {"first_name": user.first_name, "last_name": user.last_name}

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_context_data(self, **kwargs):
        latest = self.latest_request
        if latest is not None and latest.status == VolunteerRequest.Status.DENIED:
            kwargs.setdefault("denied_request", latest)
        return super().get_context_data(**kwargs)

    def form_valid(self, form):
        user, tournament = self.request.user, self.tournament
        data = form.cleaned_data
        try:
            with transaction.atomic():
                volunteer_request = VolunteerRequest.objects.create(
                    tournament=tournament,
                    user=user,
                    first_name=data["first_name"],
                    last_name=data["last_name"],
                    note=data["note"],
                )
                volunteer_request.leagues.set(data.get("leagues", []))
                notify_hosts(
                    tournament,
                    f"{volunteer_request.full_name} asked to volunteer at {tournament.name}.",
                    exclude=user,
                )
        except IntegrityError:
            # A double submit: the first POST already left a pending request.
            return redirect("tournament:volunteer_request", slug=tournament.slug)
        messages.success(
            self.request,
            "Request sent. The hosts will review it, and you will get an email once they decide.",
        )
        return redirect("tournament:volunteer_request", slug=tournament.slug)
