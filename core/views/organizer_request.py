"""Organizer requests: a non-admin asks for a tournament, a region admin approves or declines."""

import logging
import smtplib

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from core.forms.tournament import OrganizerRequestForm, TournamentCreateForm
from core.models import OrganizerRequest, PendingToast, User
from core.regions import REGIONS
from core.scopes import can_create_tournaments, reviewable_requests
from core.views.tournament import SLUG_RACE_MESSAGE, create_tournament

logger = logging.getLogger(__name__)

_CREATE_FIELDS = ["name", "slug", "region", "start_date", "end_date", "timezone", "description"]


def reviewers_for(organizer_request) -> list[User]:
    """Active admins of the request's region, or the site admins when it has none."""
    admins = User.objects.filter(
        is_active=True, region_admin_roles__region=organizer_request.region
    ).distinct()
    return list(admins) or list(User.objects.filter(is_active=True, is_superuser=True))


def _notify(recipients, *, level, text, subject, body):
    """In-app toast for every recipient plus a best-effort email."""
    PendingToast.objects.bulk_create(
        PendingToast(recipient=user, level=level, text=text) for user in recipients
    )
    emails = [user.email for user in recipients if user.email]
    if not emails:
        return
    try:
        send_mail(subject=subject, message=body, from_email=None, recipient_list=emails)
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        # The toast already carries the news; a mail outage must not fail the request.
        logger.warning("send_mail failed for organizer request notification: %s", exc)


#: Pending requests one person may have at once; each one mails every admin of its region.
MAX_PENDING_PER_USER = 5


class OrganizerRequestCreateView(LoginRequiredMixin, FormView):
    template_name = "organizer_request/form.html"
    form_class = OrganizerRequestForm

    def dispatch(self, request, *args, **kwargs):
        if can_create_tournaments(request.user):
            return redirect("core:tournament_create")
        return super().dispatch(request, *args, **kwargs)

    def form_valid(self, form):
        form.instance.requester = self.request.user
        pending = OrganizerRequest.objects.filter(
            requester=self.request.user, status=OrganizerRequest.Status.PENDING
        ).count()
        if pending >= MAX_PENDING_PER_USER:
            form.add_error(
                None,
                _(
                    "You already have %(count)s requests waiting for a decision. "
                    "Wait for an answer before asking for more."
                )
                % {"count": pending},
            )
            return self.form_invalid(form)
        try:
            with transaction.atomic():
                organizer_request = form.save()
        except IntegrityError:
            form.add_error("slug", _("You already have a pending request for this slug."))
            return self.form_invalid(form)
        review_url = self.request.build_absolute_uri(
            reverse("core:organizer_request_review", kwargs={"pk": organizer_request.pk})
        )
        _notify(  # to somebody else: in English
            reviewers_for(organizer_request),
            level=PendingToast.Level.INFO,
            text=f"{self.request.user.email} asked to organize {organizer_request.name}.",
            subject=f"Tournament request: {organizer_request.name}",  # not translated
            body=(
                f"{self.request.user.email} would like to organize "
                f"{organizer_request.name} ({organizer_request.start_date} to "
                f"{organizer_request.end_date}) in {REGIONS[organizer_request.region].name}.\n\n"
                f"{organizer_request.message}\n\nReview it here:\n{review_url}\n"
            ),
        )
        messages.success(
            self.request,
            _("Request sent to the %(region)s admins. You will be notified here once they decide.")
            % {"region": organizer_request.get_region_display()},
        )
        return redirect("core:organizer_request_list")


class OrganizerRequestListView(LoginRequiredMixin, TemplateView):
    """The caller's own requests, plus the pending ones they can decide."""

    template_name = "organizer_request/list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx["to_review"] = reviewable_requests(user)
        ctx["mine"] = user.organizer_requests.select_related("tournament")
        ctx["can_request"] = not can_create_tournaments(user)
        return ctx


class OrganizerRequestReviewView(LoginRequiredMixin, FormView):
    """The create form prefilled from the request; approve creates, decline just closes it.

    Anyone but a reviewer of the request's region gets a 404, like a missing pk.
    """

    template_name = "organizer_request/review.html"
    form_class = TournamentCreateForm

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        self.organizer_request = get_object_or_404(
            reviewable_requests(request.user), pk=kwargs["pk"]
        )
        return super().dispatch(request, *args, **kwargs)

    def get_initial(self):
        req = self.organizer_request
        return {name: getattr(req, name) for name in _CREATE_FIELDS}

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def get_context_data(self, **kwargs):
        return super().get_context_data(organizer_request=self.organizer_request, **kwargs)

    def post(self, request, *args, **kwargs):
        if "decline" in request.POST:
            return self._decline()
        return super().post(request, *args, **kwargs)

    def _lock_pending(self) -> OrganizerRequest:
        # A second reviewer deciding at the same moment finds it no longer pending.
        locked = OrganizerRequest.objects.select_for_update().filter(
            pk=self.organizer_request.pk, status=OrganizerRequest.Status.PENDING
        )
        req = locked.first()
        if req is None:
            raise Http404
        return req

    def _mark_decided(self, req, status, tournament=None):
        req.status = status
        req.decided_by = self.request.user
        req.decided_at = timezone.now()
        req.tournament = tournament
        req.save(update_fields=["status", "decided_by", "decided_at", "tournament"])

    def _decline(self):
        with transaction.atomic():
            req = self._lock_pending()
            self._mark_decided(req, OrganizerRequest.Status.DECLINED)
        _notify(  # to somebody else: in English
            [req.requester],
            level=PendingToast.Level.WARNING,
            text=f"Your request to organize {req.name} was declined.",  # not translated
            subject=f"Tournament request declined: {req.name}",  # not translated
            body=(
                f"Your request to organize {req.name} in {REGIONS[req.region].name} was declined. "
                "Contact the region admins for details.\n"  # not translated
            ),
        )
        messages.info(self.request, _("Declined %(name)s.") % {"name": req.name})
        return redirect("core:organizer_request_list")

    def form_valid(self, form):
        try:
            with transaction.atomic():
                req = self._lock_pending()
                tournament = create_tournament(form, req.requester)
                self._mark_decided(req, OrganizerRequest.Status.APPROVED, tournament)
        except IntegrityError:
            form.add_error("slug", SLUG_RACE_MESSAGE)
            return self.form_invalid(form)
        dashboard_url = self.request.build_absolute_uri(
            reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        )
        _notify(  # to somebody else: in English
            [req.requester],
            level=PendingToast.Level.SUCCESS,
            text=f"{tournament.name} was approved. You are its host.",
            subject=f"Tournament approved: {tournament.name}",  # not translated
            body=(
                f"Your request to organize {tournament.name} was approved and you are "
                f"its host. Start setting it up here:\n{dashboard_url}\n"  # not translated
            ),
        )
        created = _("Created %(tournament)s; %(person)s is host.")
        messages.success(
            self.request, created % {"tournament": tournament.name, "person": req.requester}
        )
        return redirect("tournament:dashboard", slug=tournament.slug)
