"""Pages of Volunteer applications for the organizers: the applications started and not sent, and
the record of the mail sent to volunteers. A league committee sees neither: both name people no
organizer has vetted yet."""

from django.shortcuts import get_object_or_404
from django.views.generic import TemplateView

from core.mail.html_text import html_to_text
from core.mail.models import MailTemplate
from core.mail.volunteer_texts import volunteer_mail_log
from core.mixins import CapabilityRequiredMixin
from core.people.applications import applications_closed
from core.people.drafts import unsent_drafts
from core.roles import Cap
from core.views.applications import application_tabs

#: ``{purpose: its label}``, to say which kind of mail a row is.
_KIND_LABELS = dict(MailTemplate.Purpose.choices)


def _labelled(row):
    """``row`` with ``kind_label``: which kind of mail it is ("Role assigned"), the label of the
    purpose it is tagged with."""
    row.kind_label = next((_KIND_LABELS[tag] for tag in row.types if tag in _KIND_LABELS), "")
    return row


class ApplicationDraftsView(CapabilityRequiredMixin, TemplateView):
    """The Drafts tab: who started an application and did not send it, and who reminded them
    when. Nobody reads a draft, so the page shows none of its answers."""

    template_name = "people/applications_drafts.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        drafts = list(
            unsent_drafts(self.tournament)
            .select_related("user", "last_reminded_by")
            .order_by("-updated_at", "-pk")
        )
        reminded = [draft for draft in drafts if draft.last_reminded_at]
        return super().get_context_data(
            tabs=application_tabs(self, "drafts"),
            drafts=drafts,
            last_reminder=max(reminded, key=lambda draft: draft.last_reminded_at, default=None),
            closed=applications_closed(self.tournament),
            **kwargs,
        )


class VolunteerMailLogView(CapabilityRequiredMixin, TemplateView):
    """Mail sent to volunteers, newest first, sent or failed: the application e-mails and the
    role e-mails, each with its kind. Mail to the approvers, teams and mentors is not listed: it
    is the organizers' (``core.mail``)."""

    template_name = "people/volunteer_mail_log.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE
    SHOWN = 200

    def get_context_data(self, **kwargs):
        log = volunteer_mail_log(self.tournament)
        return super().get_context_data(
            tabs=application_tabs(self, None),
            emails=[_labelled(row) for row in log[: self.SHOWN]],
            total=log.count(),
            **kwargs,
        )


class VolunteerMailDetailView(CapabilityRequiredMixin, TemplateView):
    """One mail sent to a volunteer: to whom, its kind, its state and what it said."""

    template_name = "people/volunteer_mail_detail.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        email = get_object_or_404(volunteer_mail_log(self.tournament), pk=self.kwargs["pk"])
        return super().get_context_data(
            email=_labelled(email),
            body=email.plain_body or html_to_text(email.html_body),
            **kwargs,
        )
