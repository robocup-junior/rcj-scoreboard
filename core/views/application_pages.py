"""Pages of Volunteer applications for those who manage volunteers: the applications started
and not sent, and the record of the mails to applicants."""

from django.shortcuts import get_object_or_404
from django.views.generic import TemplateView

from core.mail.html_text import html_to_text
from core.mail.texts import VOLUNTEER_DEFAULTS
from core.mail.volunteer_texts import volunteer_mail_log
from core.mixins import CapabilityRequiredMixin
from core.people.applications import applications_closed
from core.people.drafts import unsent_drafts
from core.roles import Cap
from core.views.applications import application_tabs

#: ``{purpose: the text's name}``, to name the text a mail row was written from.
_TEXT_NAMES = {purpose.value: name for purpose, (name, _, _) in VOLUNTEER_DEFAULTS.items()}


def _named(row):
    """``row`` with ``text_name``: the volunteer text it was written from."""
    row.text_name = next((_TEXT_NAMES[kind] for kind in row.types if kind in _TEXT_NAMES), "")
    return row


class ApplicationDraftsView(CapabilityRequiredMixin, TemplateView):
    """The Drafts tab: who started an application and did not send it, and who reminded them
    when. Nobody reads a draft, so the page shows none of its answers."""

    template_name = "people/applications_drafts.html"
    required_caps = Cap.VOLUNTEERS_MANAGE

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
    """The mails to volunteer applicants, newest first, sent or failed. Mail to the approvers,
    teams and mentors is not listed: it is the organizers' (``core.mail``)."""

    template_name = "people/volunteer_mail_log.html"
    required_caps = Cap.VOLUNTEERS_MANAGE
    SHOWN = 200

    def get_context_data(self, **kwargs):
        log = volunteer_mail_log(self.tournament)
        return super().get_context_data(
            tabs=application_tabs(self, None),
            emails=[_named(row) for row in log[: self.SHOWN]],
            total=log.count(),
            **kwargs,
        )


class VolunteerMailDetailView(CapabilityRequiredMixin, TemplateView):
    """One mail of the volunteer mail record: to whom, its state and what it said."""

    template_name = "people/volunteer_mail_detail.html"
    required_caps = Cap.VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        email = get_object_or_404(volunteer_mail_log(self.tournament), pk=self.kwargs["pk"])
        return super().get_context_data(
            email=_named(email),
            body=email.plain_body or html_to_text(email.html_body),
            **kwargs,
        )
