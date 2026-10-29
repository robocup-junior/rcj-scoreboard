"""Volunteer requests: a signed-in visitor asks to volunteer at a public tournament.

The request page doubles as its status page; a host approves or denies on the
Referees page. Refereeing is the only volunteer role so far (#189 tracks
others), so the form asks what the join link's does and approval enlists the
requester exactly like joining with the link.
"""

import logging
import smtplib
from functools import cached_property

from django import forms
from django.contrib import messages
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import View
from django.views.generic.edit import FormView
from django_ratelimit.core import is_ratelimited

from core.archive import TournamentArchived, lock_tournament
from core.mixins import CapabilityRequiredMixin, LoginRequiredVisibleMixin, archived_response
from core.models import PendingToast, VolunteerRequest
from core.roles import Cap
from core.views.join import JoinForm, enlist_referee, notify_hosts, qr_svg

logger = logging.getLogger(__name__)

SUBMIT_RATE = "10/h"
_RATELIMIT_GROUP = "core.volunteer.submit"


def volunteer_link(request, tournament) -> dict | None:
    """Template context for the request URL and its QR code; None while requests are closed."""
    if not tournament.accepts_volunteer_requests:
        return None
    url = request.build_absolute_uri(
        reverse("tournament:volunteer_request", kwargs={"slug": tournament.slug})
    )
    return {"url": url, "qr_svg": qr_svg(url, title="QR code for the volunteer request link")}


def _decision_toast_text(tournament, status) -> str:
    """The requester's toast for a decision; the status page matches on it to consume it."""
    if status == VolunteerRequest.Status.APPROVED:
        return f"You are now a referee at {tournament.name}."
    return f"Your request to volunteer at {tournament.name} was declined."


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
    # An archived tournament takes no requests: the page itself answers "closed" (and a
    # request racing the archive is refused under the tournament lock in form_valid).
    allow_when_archived = True

    def dispatch(self, request, *args, **kwargs):
        # Closed reads the same for everyone, so a stale printed QR code says so before
        # the sign-in round trip through the visitor's inbox.
        if not request.user.is_authenticated and not self.tournament.accepts_volunteer_requests:
            self.ensure_visible(request)
            return self._render(status=404, closed=True)
        return super().dispatch(request, *args, **kwargs)

    @cached_property
    def latest_request(self) -> VolunteerRequest | None:
        if not self.request.user.is_authenticated:
            return None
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
        initial = {"first_name": user.first_name, "last_name": user.last_name}
        latest = self.latest_request
        if latest is not None and latest.status == VolunteerRequest.Status.DENIED:
            # Asking again starts from what they sent last time.
            initial["leagues"] = list(latest.leagues.filter(tournament=self.tournament))
            initial["note"] = latest.note
        return initial

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_context_data(self, **kwargs):
        latest = self.latest_request
        if latest is not None and latest.status == VolunteerRequest.Status.DENIED:
            kwargs.setdefault("denied_request", latest)
        shown = kwargs.get("denied_request") or kwargs.get("volunteer_request")
        if shown is not None and shown.status != VolunteerRequest.Status.PENDING:
            self._consume_decision_toast(shown)
        return super().get_context_data(**kwargs)

    def _consume_decision_toast(self, volunteer_request):
        """Mark the decision's undelivered toast delivered: this page already says it."""
        PendingToast.objects.filter(
            recipient=self.request.user,
            delivered_at__isnull=True,
            text=_decision_toast_text(self.tournament, volunteer_request.status),
        ).update(delivered_at=timezone.now())

    def form_valid(self, form):
        user, tournament = self.request.user, self.tournament
        data = form.cleaned_data
        try:
            with transaction.atomic():
                lock_tournament(tournament.pk)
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
        except TournamentArchived as exc:
            return archived_response(self.request, exc.tournament)
        except IntegrityError:
            # A double submit: the first POST already left a pending request.
            return redirect("tournament:volunteer_request", slug=tournament.slug)
        messages.success(
            self.request,
            "Request sent. The hosts will review it, and you will get an email once they decide.",
        )
        return redirect("tournament:volunteer_request", slug=tournament.slug)


def _notify_requester(volunteer_request, *, level, text, subject, body):
    """In-app toast plus a best-effort email to the requester."""
    user = volunteer_request.user
    PendingToast.objects.create(recipient=user, level=level, text=text)
    if not user.email:
        return
    try:
        send_mail(subject=subject, message=body, from_email=None, recipient_list=[user.email])
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        # The decision is saved and the toast carries it; a mail outage must not fail it.
        logger.warning(
            "send_mail failed for volunteer request %s notification: %s", volunteer_request.pk, exc
        )


class VolunteerRequestDecideView(CapabilityRequiredMixin, View):
    """POST ``action=approve|deny`` on one of the tournament's pending volunteer requests."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        try:
            return self._decide(request, **kwargs)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)

    def _decide(self, request, **kwargs):
        # Scoped to the URL tournament so a foreign pk 404s.
        target = get_object_or_404(self.tournament.volunteer_requests, pk=kwargs["pk"])
        action = request.POST.get("action")
        if action not in ("approve", "deny"):
            return self._back()
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            # A double click, or a second host deciding at the same moment, finds it decided.
            req = (
                VolunteerRequest.objects.select_for_update()
                .filter(pk=target.pk, status=VolunteerRequest.Status.PENDING)
                .first()
            )
            if req is not None:
                if action == "approve":
                    self._enlist(req)
                req.status = (
                    VolunteerRequest.Status.APPROVED
                    if action == "approve"
                    else VolunteerRequest.Status.DENIED
                )
                req.decided_by = request.user
                req.decided_at = timezone.now()
                req.save(update_fields=["status", "decided_by", "decided_at"])
        if req is None:
            messages.info(request, f"The request from {target.full_name} was already decided.")
        elif action == "approve":
            self._notify_approved(req)
            messages.success(request, f"Approved {req.full_name}. They are now a referee.")
        elif self.tournament.referees.filter(user=req.user).exists():
            # They joined another way while it waited; "declined" would tell a referee otherwise.
            messages.info(
                request,
                f"Closed the request from {req.full_name}, who is already a referee. "
                "They were not notified.",
            )
        else:
            self._notify_denied(req)
            messages.info(request, f"Denied the request from {req.full_name}.")
        return self._back()

    def _back(self):
        return redirect("tournament:referee_list", slug=self.tournament.slug)

    def _enlist(self, req):
        """Make the requester a referee, unless they became one meanwhile (e.g. the join link)."""
        tournament = self.tournament
        if not tournament.referees.filter(user=req.user).exists():
            try:
                with transaction.atomic():
                    enlist_referee(
                        tournament,
                        req.user,
                        first_name=req.first_name,
                        last_name=req.last_name,
                        leagues=req.leagues.filter(tournament=tournament),
                        actor=self.request.user,
                    )
                return
            except IntegrityError:
                pass  # they joined with the join link a moment ago

    def _notify_approved(self, req):
        tournament = self.tournament
        my_matches_url = self.request.build_absolute_uri(
            reverse("tournament:my_matches", kwargs={"slug": tournament.slug})
        )
        _notify_requester(
            req,
            level=PendingToast.Level.SUCCESS,
            text=_decision_toast_text(tournament, VolunteerRequest.Status.APPROVED),
            subject=f"You are a referee at {tournament.name}",
            body=(
                f"Your request to volunteer at {tournament.name} was approved, and you are "
                "now on its referee list. Your matches will show up here:\n"
                f"{my_matches_url}\n"
            ),
        )

    def _notify_denied(self, req):
        tournament = self.tournament
        body = f"Your request to volunteer at {tournament.name} was declined.\n"
        if tournament.accepts_volunteer_requests:
            # The same offer the volunteer page makes after a decline.
            volunteer_url = self.request.build_absolute_uri(
                reverse("tournament:volunteer_request", kwargs={"slug": tournament.slug})
            )
            body += f"You can send a new request here:\n{volunteer_url}\n"
        else:
            body += "Contact the organizers for details.\n"
        _notify_requester(
            req,
            level=PendingToast.Level.WARNING,
            text=_decision_toast_text(tournament, VolunteerRequest.Status.DENIED),
            subject=f"Volunteer request declined: {tournament.name}",
            body=body,
        )
