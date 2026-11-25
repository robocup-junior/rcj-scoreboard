"""Volunteer requests: a signed-in visitor asks to volunteer at a public tournament.

The request page doubles as its status page; a host approves or denies on the
Referees page. Approval adds a volunteer and, when requested, enlists them as a
referee exactly like joining with the link.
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
from core.mixins import LoginRequiredVisibleMixin, RoleRequiredMixin, archived_response
from core.models import PendingToast, VolunteerRequest
from core.roles import Cap
from core.views.join import JoinForm, enlist_referee, notify_hosts, qr_svg
from core.volunteers.default_roles import (
    HOST_ADDED,
    SELF_ADDED,
    chosen_role_keys,
    grant_default_roles,
    role_ticks,
)
from core.volunteers.models import Volunteer
from core.volunteers.requests import PEER, decider_kind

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


def _decision_toast_text(tournament, status, *, referee=True) -> str:
    """The requester's toast for a decision; the status page matches on it to consume it."""
    if status == VolunteerRequest.Status.APPROVED:
        role = "referee" if referee else "volunteer"
        return f"You are now a {role} at {tournament.name}."
    return f"Your request to volunteer at {tournament.name} was declined."


class VolunteerRequestForm(JoinForm):
    note = forms.CharField(
        label="Note to the organizers",
        required=False,
        max_length=1000,
        widget=forms.Textarea(attrs={"rows": 3}),
        help_text="Optional, e.g. your refereeing experience or when you can help.",
    )

    referee = forms.BooleanField(
        label="I can referee",
        required=False,
        initial=True,
        help_text="Untick if you want to help in another way.",
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # This form asks only for preferred leagues: those count as both can and want.
        self.fields.pop("wanted_leagues", None)
        if "leagues" in self.fields:
            self.fields["leagues"].label = "Preferred leagues"
            self.fields["leagues"].help_text = "The leagues you would like to referee."
            self.fields["leagues"].required = False

    def clean(self):
        cleaned = super().clean()
        if (
            cleaned.get("referee")
            and "leagues" in self.fields
            and not cleaned.get("leagues")
            and "leagues" not in self.errors
        ):
            self.add_error("leagues", "Choose the leagues you can referee, or untick referee.")
        return cleaned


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
        if (
            latest is not None
            and latest.status == VolunteerRequest.Status.APPROVED
            and not latest.referee
            and tournament.volunteers.filter(user=self.request.user).exists()
        ):
            return self._render(volunteer_request=latest)
        if latest is not None and latest.status == VolunteerRequest.Status.PENDING:
            return self._render(volunteer_request=latest)
        if not tournament.accepts_volunteer_requests:
            return self._render(status=404, closed=True)
        if self.staff.has_role and (
            latest is None or latest.status == VolunteerRequest.Status.DENIED
        ):
            # VA-03: someone who already holds a role has no use for "Request to volunteer"
            # (the button is hidden for them), so a typed or bookmarked URL says so too.
            messages.info(self.request, "You already have a role in this tournament.")
            return redirect("tournament:dashboard", slug=tournament.slug)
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
            text=_decision_toast_text(
                self.tournament, volunteer_request.status, referee=volunteer_request.referee
            ),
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
                    referee=data["referee"],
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
            "Request sent. The organizers will review it, and you will get an email once they decide.",
        )
        return redirect("tournament:volunteer_request", slug=tournament.slug)


def ensure_volunteer(
    tournament, user, *, first_name, last_name, leagues, note="", disciplines=()
) -> Volunteer:
    """The volunteer-manager row for ``user``: one linked to the account, or one with the same
    email (now linked), else a new one."""
    volunteer = tournament.volunteers.filter(user=user).first()
    if volunteer is None and user.email:
        volunteer = tournament.volunteers.filter(email__iexact=user.email, user=None).first()
        if volunteer is not None:
            volunteer.user = user
            volunteer.save(update_fields=["user"])
    if volunteer is None:
        sports = {lg.league_type for lg in leagues} | set(disciplines)
        volunteer = Volunteer.objects.create(
            tournament=tournament,
            first_name=first_name,
            last_name=last_name,
            email=user.email.lower(),
            user=user,
            league_type=sports.pop() if len(sports) == 1 else "",
            preferences=note,
        )
    combined = list(dict.fromkeys([*volunteer.discipline_list, *disciplines]))
    if combined != volunteer.discipline_list:
        volunteer.set_disciplines(combined)
        volunteer.save(update_fields=["league_type", "disciplines"])
    return volunteer


def approve_without_decider(
    request, link, first_name, last_name, can, wanted, *, referee=True
) -> None:
    """A join link marked auto-approve (R16): record an approved request, make the volunteer row
    and give the link's preset roles, with nobody deciding. The host who set the link up chose this,
    and is shown as the granter."""
    tournament, user = link.tournament, request.user
    volunteer_request = VolunteerRequest.objects.create(
        tournament=tournament,
        user=user,
        first_name=first_name,
        last_name=last_name,
        referee=referee,
        join_link=link,
        status=VolunteerRequest.Status.APPROVED,
        decided_at=timezone.now(),
    )
    volunteer_request.leagues.set(wanted)
    volunteer_request.can_leagues.set([league for league in can if league not in wanted])
    ensure_volunteer(
        tournament,
        user,
        first_name=first_name,
        last_name=last_name,
        leagues=list(can),
        disciplines=link.join_disciplines,
    )
    grant_default_roles(
        request,
        tournament,
        user,
        granted_by=link.created_by,
        reason=f"joined through the auto-approve join link {link.label!r}",
        keys=link.role_keys,
    )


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


class _VolunteerRequestDeciderMixin(RoleRequiredMixin):
    """Who may decide a request: hosts, the committees of the requested leagues' sports and, if
    the tournament allows it, its other volunteers (``core.volunteers.requests``)."""

    @cached_property
    def target(self) -> VolunteerRequest:
        # Scoped to the URL tournament so a foreign pk 404s.
        return get_object_or_404(self.tournament.volunteer_requests, pk=self.kwargs["pk"])

    @cached_property
    def decider(self) -> str | None:
        return decider_kind(self.request.user, self.tournament, self.staff, self.target)

    def has_required_role(self, user, tournament) -> bool:
        return self.decider is not None

    def permission_denied_message(self) -> str:
        return (
            "Only the tournament's organizers, the committee of the requested league's sport and "
            "(if the organizers allow it) its other volunteers can decide a volunteer request."
        )


class VolunteerRequestDecideView(_VolunteerRequestDeciderMixin, View):
    """POST ``action=approve|deny`` on one of the tournament's pending volunteer requests.

    Accepting makes a volunteer record with the roles the approver ticked (default: the
    tournament's default roles; never more than the approver may give: a host any staff role,
    anyone else the roles they hold themselves), and a referee if they ticked refereeing.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        try:
            return self._decide(request, **kwargs)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)

    def _decide(self, request, **kwargs):
        target = self.target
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
                    if req.referee:
                        self._enlist(req)
                    self._add_volunteer(req)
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
            messages.success(
                request,
                f"Accepted {req.full_name}: now a volunteer"
                + (" and a referee." if req.referee else "."),
            )
        elif req.referee and self.tournament.referees.filter(user=req.user).exists():
            # They joined another way while it waited; "declined" would tell a referee otherwise.
            messages.info(
                request,
                f"Closed the request from {req.full_name}, who is already a referee. "
                "They were not notified.",
            )
        else:
            self._notify_denied(req)
            messages.info(request, f"Declined the request from {req.full_name}.")
        return self._back()

    def _back(self):
        """Back to where the decision was made: Volunteer Accounts for staff, else the
        dashboard (VA-02: the Referees page no longer holds requests)."""
        if Cap.STAFF_GRANT in self.staff.caps():
            return redirect("tournament:staff_roles", slug=self.tournament.slug)
        return redirect("tournament:dashboard", slug=self.tournament.slug)

    def _enlist(self, req):
        """Make the requester a referee, unless they became one meanwhile (e.g. the join link)."""
        tournament = self.tournament
        if not tournament.referees.filter(user=req.user).exists():
            try:
                with transaction.atomic():
                    wanted = list(req.leagues.filter(tournament=tournament))
                    can_only = req.can_leagues.filter(tournament=tournament)
                    enlist_referee(
                        tournament,
                        req.user,
                        first_name=req.first_name,
                        last_name=req.last_name,
                        leagues=wanted + [league for league in can_only if league not in wanted],
                        wanted=wanted,
                        actor=self.request.user,
                    )
                return
            except IntegrityError:
                pass  # they joined with the join link a moment ago

    def _add_volunteer(self, req):
        """The volunteer-manager row for the requester, with the tournament's default roles.

        An existing row linked to the account, or one with the same email, is reused. Roles:
        a host or committee accepting is "added by a host" (the roles that person may grant);
        another volunteer accepting is a peer add, so the tournament's self/peer-added
        setting decides whether the default roles apply at all.
        """
        tournament, user = self.tournament, req.user
        ensure_volunteer(
            tournament,
            user,
            first_name=req.first_name,
            last_name=req.last_name,
            leagues=list(req.leagues.all()) + list(req.can_leagues.all()),
            note=req.note,
            disciplines=req.join_link.join_disciplines if req.join_link_id else (),
        )
        actor = self.request.user
        post = self.request.POST
        if post.get("grant_roles_shown"):
            keys = chosen_role_keys(post.getlist("grant_roles"), tournament, actor)
        else:
            # No tick list posted: the pre-ticked defaults (the join link's roles, if the request
            # came through one), still only what the approver may give.
            keys = [
                tick.key
                for tick in role_ticks(
                    tournament,
                    actor,
                    ticked=req.join_link.role_keys if req.join_link_id else None,
                    added_by=SELF_ADDED if self.decider == PEER else HOST_ADDED,
                )
                if tick.checked
            ]
        grant_default_roles(
            self.request,
            tournament,
            user,
            actor=actor,
            granted_by=actor,
            reason="volunteer request approved",
            keys=keys,
        )

    def _notify_approved(self, req):
        tournament = self.tournament
        role = "referee" if req.referee else "volunteer"
        page = "tournament:my_matches" if req.referee else "tournament:volunteer_request"
        destination = self.request.build_absolute_uri(
            reverse(page, kwargs={"slug": tournament.slug})
        )
        detail = (
            "now on its referee list. Your matches will show up here:"
            if req.referee
            else "now a volunteer. View your request here:"
        )
        _notify_requester(
            req,
            level=PendingToast.Level.SUCCESS,
            text=_decision_toast_text(
                tournament, VolunteerRequest.Status.APPROVED, referee=req.referee
            ),
            subject=f"You are a {role} at {tournament.name}",
            body=(
                f"Your request to volunteer at {tournament.name} was approved, and you are "
                f"{detail}\n{destination}\n"
            ),
        )

    def _notify_denied(self, req):
        tournament = self.tournament
        body = f"Your request to volunteer at {tournament.name} was declined.\n"
        already_referee = not req.referee and tournament.referees.filter(user=req.user).exists()
        if tournament.accepts_volunteer_requests and not already_referee:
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
