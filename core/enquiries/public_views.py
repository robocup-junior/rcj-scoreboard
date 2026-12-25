"""Asking: the public contact form, and the question a signed-in volunteer asks (from a step of
their checklist, or about nothing in particular, also before they applied).

Both open an enquiry (``core.enquiries.service.open_enquiry``) and send no e-mail.
"""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.utils import translation
from django.utils.translation import gettext, gettext_lazy
from django.views.generic import TemplateView
from django_ratelimit.core import is_ratelimited

from core.archive import lock_tournament
from core.enquiries import service
from core.enquiries.forms import AskForm, ContactForm
from core.enquiries.models import Enquiry, EnquiryMessage
from core.i18n.choice import ENGLISH
from core.mixins import OwnRecordVisibleMixin, PublicOrMemberMixin
from core.people.checklist import step_label
from core.ratelimit import client_ip
from core.views.volunteer_form import SUBMIT_RATE, SUBMIT_RATELIMIT_GROUP

CONTACT_RATELIMIT_GROUP = "core.enquiries.contact"
#: Messages one network address may send through the contact form.
CONTACT_RATE = "5/h"
TOO_MANY = gettext_lazy("You sent too many messages. Try again in an hour.")


class ContactView(PublicOrMemberMixin, TemplateView):
    """``/t/<slug>/contact/``: anyone writes to the tournament. Guarded like the volunteer
    form (a budget per hour, here per network address because the sender has no account), and
    by a field people do not see: a message that fills it is dropped, and the sender is told
    it was sent."""

    template_name = "enquiries/contact.html"

    def _done(self):
        messages.success(self.request, gettext("Sent. We answer by e-mail."))
        return redirect("tournament:contact", slug=self.tournament.slug)

    def get(self, request, *args, **kwargs):
        user = request.user
        initial = (
            {"name": user.get_full_name(), "email": user.email} if user.is_authenticated else {}
        )
        form = ContactForm(tournament=self.tournament, initial=initial)
        return self.render_to_response(self.get_context_data(form=form))

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        form = ContactForm(request.POST, tournament=tournament)
        if is_ratelimited(
            request,
            group=CONTACT_RATELIMIT_GROUP,
            key=client_ip,
            rate=CONTACT_RATE,
            method="POST",
            increment=True,
        ):
            messages.error(request, TOO_MANY)
            return self.render_to_response(self.get_context_data(form=form), status=429)
        if form.is_trapped:
            return self._done()
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(form=form))
        data = form.cleaned_data
        with transaction.atomic():
            lock_tournament(tournament.pk)
            service.open_enquiry(
                tournament,
                source=Enquiry.Source.FORM,
                from_name=data["name"],
                from_email=data["email"],
                subject=data["subject"],
                body=data["message"],
                category=data["category"],
                sport=data["sport"],
                person=service.person_with_address([tournament], data["email"]),
            )
        return self._done()


def earlier_questions(tournament, user) -> list[dict]:
    """What ``user`` asked in ``tournament``, newest first, each with what the staff answered.
    Staff notes are never part of it."""
    asked = (
        Enquiry.objects.filter(tournament=tournament, asker=user)
        .order_by("-created_at", "-pk")
        .prefetch_related("messages")
    )
    rows = []
    for enquiry in asked:
        thread = [m for m in enquiry.messages.all() if m.kind != EnquiryMessage.Kind.NOTE]
        rows.append(
            {
                "enquiry": enquiry,
                "about": step_label(tournament, enquiry.step),
                "question": thread[0].body if thread else "",
                "later": thread[1:],
            }
        )
    return rows


class VolunteerAskView(OwnRecordVisibleMixin, TemplateView):
    """``/t/<slug>/volunteer/ask/``: a signed-in person asks the people who manage volunteers.
    ``?step=`` names the checklist step the question is about. Below the form: their earlier
    questions and the answers. Counts against the volunteer form's budget per hour."""

    template_name = "enquiries/ask.html"

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)  # first: a missing slug must answer like a private one
        return super().dispatch(request, *args, **kwargs)

    def _page(self, form, status=200):
        step = self.request.GET.get("step", "")
        about = step_label(self.tournament, step)
        return self.render_to_response(
            self.get_context_data(
                form=form,
                step=step if about else "",
                about=about,
                questions=earlier_questions(self.tournament, self.request.user),
                reply_kind=EnquiryMessage.Kind.REPLY,
            ),
            status=status,
        )

    def get(self, request, *args, **kwargs):
        return self._page(AskForm())

    def post(self, request, *args, **kwargs):
        tournament = self.tournament
        user = request.user
        form = AskForm(request.POST)
        if is_ratelimited(
            request,
            group=SUBMIT_RATELIMIT_GROUP,
            key="user",
            rate=SUBMIT_RATE,
            method="POST",
            increment=True,
        ):
            messages.error(request, TOO_MANY)
            return self._page(form, status=429)
        if not form.is_valid():
            return self._page(form)
        step = request.GET.get("step", "")
        with translation.override(ENGLISH):  # the subject is for the organizers
            about = step_label(tournament, step)
        with transaction.atomic():
            lock_tournament(tournament.pk)
            service.open_enquiry(
                tournament,
                source=Enquiry.Source.QUESTION,
                from_name=user.get_full_name(),
                from_email=user.email,
                subject=f"Question about: {about}" if about else "",  # not translated
                body=form.cleaned_data["message"],
                step=step if about else "",
                person=tournament.people.filter(user=user).first(),
                asker=user,
            )
        sent = gettext(
            "Sent your question. The answer comes by e-mail to %(email)s and shows on this page."
        )
        messages.success(request, sent % {"email": user.email})
        return redirect("tournament:volunteer_ask", slug=tournament.slug)
