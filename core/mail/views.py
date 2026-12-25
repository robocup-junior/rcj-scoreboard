"""The mail scope mixin, and click and open tracking.

The two tracking views are public on purpose: ``tracking_token`` is the whole credential, and an
unknown one gets the same kind of answer as a known one.
"""

from contextlib import suppress

from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import redirect
from django.views.generic import View

from core.mixins import CapabilityRequiredMixin
from core.models import League, OutboundEmail, Team
from core.roles import Cap, Sport

# A transparent 1x1 GIF.
_TRACKING_PIXEL_GIF = (
    b"GIF89a\x01\x00\x01\x00\x80\x00\x00\x00\x00\x00\xff\xff\xff!\xf9\x04"
    b"\x01\x00\x00\x00\x00,\x00\x00\x00\x00\x01\x00\x01\x00\x00\x02\x01L\x00;"
)

# Where an unknown token or link key leads.
_CLICK_FALLBACK_REDIRECT = "/"


class _MailScopeMixin(CapabilityRequiredMixin):
    """Mail reaches only the teams of leagues whose sport the caller holds ``mail.send`` in
    (hosts: every team). Compose, the sent log and the email detail all read through
    ``mail_teams`` / ``mail_emails``."""

    required_caps = Cap.MAIL_SEND

    def mail_leagues(self):
        leagues = League.objects.filter(tournament=self.tournament)
        if self.staff.everything:
            return leagues
        ids = [lg.pk for lg in leagues if Cap.MAIL_SEND in self.staff.caps(lg)]
        return leagues.filter(pk__in=ids)

    def mail_teams(self):
        return Team.objects.filter(league__in=self.mail_leagues())

    def mail_sports(self) -> list[str]:
        """Sports (``League.Type`` values) in which the caller holds ``mail.send``."""
        return [
            sport for sport in League.Type.values if Cap.MAIL_SEND in self.staff.caps(sport=sport)
        ]

    def mail_emails(self):
        """Keep ordinary recipient grants on sent history; follows grant hosts access only."""
        emails = OutboundEmail.objects.filter(tournament=self.tournament)
        if self.staff.everything:
            return emails
        sports = self.mail_sports()
        recipient = Q(pk__in=[])
        for sport in sports:
            recipient |= Q(**{f"payload__recipient_sports__{sport}": True})
        if self.sees_referees():
            recipient |= Q(for_referee=True)
        notification = (
            Q(kind__in=OutboundEmail.NOTIFICATION_KINDS)
            & ~Q(kind=OutboundEmail.Kind.FOLLOW_CONFIRM)
            & recipient
        )
        ordinary = ~Q(kind__in=OutboundEmail.NOTIFICATION_KINDS) & Q(sport__in=sports)
        return emails.filter(ordinary | notification)

    def sees_referees(self) -> bool:
        """Referee notifications are read by those who manage soccer referees."""
        return self.staff.everything or Cap.REFEREES_MANAGE in self.staff.caps(None, Sport.SOCCER)


class MailClickTrackingView(View):
    def get(self, request, token, link_key, *args, **kwargs):
        outbound = OutboundEmail.objects.filter(tracking_token=token).first()
        target = (outbound.click_map or {}).get(link_key) if outbound else None
        if outbound is None or not target:
            return redirect(_CLICK_FALLBACK_REDIRECT)
        new_status = (
            OutboundEmail.Status.CLICKED
            if outbound.status not in (OutboundEmail.Status.CLICKED, OutboundEmail.Status.ERROR)
            else None
        )
        with suppress(OutboundEmail.NotUpdated):  # archiving deleted the row since the read
            outbound.record_event("clicked", status=new_status)
        return redirect(target)


class MailOpenTrackingView(View):
    def get(self, request, token, *args, **kwargs):
        outbound = OutboundEmail.objects.filter(tracking_token=token).first()
        if outbound is not None:
            new_status = (
                OutboundEmail.Status.OPENED
                if outbound.status == OutboundEmail.Status.SENT
                else None
            )
            with suppress(OutboundEmail.NotUpdated):  # archiving deleted the row since the read
                outbound.record_event("opened", status=new_status)
        return HttpResponse(_TRACKING_PIXEL_GIF, content_type="image/gif")
