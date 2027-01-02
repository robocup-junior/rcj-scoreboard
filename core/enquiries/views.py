"""The staff side of enquiries: the list, one enquiry with its messages, and the mailbox setting.

Who sees which enquiry is ``core.enquiries.access``. Every change runs under the tournament
lock; an archived tournament refuses it. A reply's e-mail goes out after the lock is released.
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import TemplateView

from core.archive import lock_tournament
from core.enquiries import access, imap, service
from core.enquiries.forms import EnquiryMailboxForm, EnquiryUpdateForm, MessageForm
from core.enquiries.mailboxes import accounts_for, live_readers, mailbox_of
from core.enquiries.models import Enquiry, EnquiryMailbox
from core.mail.reasons import shown_reason
from core.mixins import CapabilityRequiredMixin
from core.people.checklist import step_label
from core.roles import Cap
from core.web.ui import tab_list

#: The most enquiries one tab lists.
PAGE = 200


class EnquiryListView(CapabilityRequiredMixin, TemplateView):
    """``/t/<slug>/mail/enquiries/``: the enquiries the caller sees, one tab per status."""

    template_name = "enquiries/list.html"
    required_caps = Cap.VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        get = self.request.GET
        status = get.get("status")
        if status not in Enquiry.Status.values:
            status = Enquiry.Status.OPEN
        seen = access.visible(self.tournament, self.staff)
        counts = dict(seen.values_list("status").annotate(n=Count("pk")))
        here = self.url("tournament:mail_enquiries")
        tabs = tab_list(
            status,
            [
                (
                    value,
                    f"{label} ({counts.get(value, 0)})",
                    f"{here}?{urlencode({'status': value})}",
                )
                for value, label in Enquiry.Status.choices
            ],
        )
        rows = seen.filter(status=status)
        query = " ".join((get.get("q") or "").split())
        if query:
            rows = rows.filter(
                Q(subject__icontains=query)
                | Q(from_name__icontains=query)
                | Q(from_email__icontains=query)
            )
        category = get.get("category")
        if category in Enquiry.Category.values:
            rows = rows.filter(category=category)
        assigned = get.get("assigned")
        if assigned == "me":
            rows = rows.filter(assignee=self.request.user)
        elif assigned == "nobody":
            rows = rows.filter(assignee__isnull=True)
        total = rows.count()
        rows = rows.select_related("assignee", "unassigned_from", "person").annotate(
            message_count=Count("messages")
        )
        ctx.update(
            tabs=tabs,
            status=status,
            enquiries=list(rows.order_by("-last_message_at", "-id")[:PAGE]),
            total=total,
            page=PAGE,
            filtered=bool(query or category or assigned),
            q=query,
            category=category,
            assigned=assigned,
            categories=Enquiry.Category.choices,
            assigned_choices=[("me", _("Me")), ("nobody", _("Nobody"))],
            mailbox=mailbox_of(self.tournament),
            is_organizer=access.sees_all(self.staff),
        )
        return ctx


class EnquiryDetailView(CapabilityRequiredMixin, TemplateView):
    """``/t/<slug>/mail/enquiries/<pk>/``: one enquiry. POST ``action``: ``reply`` or
    ``reply_resolve`` (an e-mail to the asker), ``note`` (for the staff, not sent) or ``update``
    (status, assignee, category). An enquiry the caller does not see is a 404."""

    template_name = "enquiries/detail.html"
    required_caps = Cap.VOLUNTEERS_MANAGE

    def _enquiry(self, *, for_update=False) -> Enquiry:
        visible = access.visible(self.tournament, self.staff)
        if for_update:
            # Delivery may change status and awaits_staff outside the tournament lock.
            visible = visible.select_for_update(of=("self",))
        enquiry = (
            visible.select_related("assignee", "unassigned_from", "person", "tournament")
            .filter(pk=self.kwargs["pk"])
            .first()
        )
        if enquiry is None:
            raise Http404("No such enquiry.")  # not translated: the 404 page shows its own words
        return enquiry

    def _reply_form(self, enquiry, data=None):
        form = MessageForm(data, prefix="reply")
        form.fields["body"].label = _("Reply by e-mail to %(email)s") % {
            "email": enquiry.from_email
        }
        return form

    @staticmethod
    def _note_form(data=None):
        form = MessageForm(data, prefix="note")
        form.fields["body"].label = _("Staff note, not sent")
        form.fields["body"].widget.attrs["rows"] = 3
        return form

    def _page(self, enquiry, **forms):
        mailbox = mailbox_of(self.tournament)
        return self.render_to_response(
            self.get_context_data(
                enquiry=enquiry,
                about=step_label(self.tournament, enquiry.step),
                thread=enquiry.messages.select_related("author", "outbound"),
                reply_form=forms.get("reply_form") or self._reply_form(enquiry),
                note_form=forms.get("note_form") or self._note_form(),
                update_form=forms.get("update_form") or EnquiryUpdateForm(instance=enquiry),
                reply_to=mailbox.address if mailbox else "",
            )
        )

    def get(self, request, *args, **kwargs):
        return self._page(self._enquiry())

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action") or "reply"
        reply = None
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            enquiry = self._enquiry(for_update=action == "update")
            if action == "update":
                form = EnquiryUpdateForm(request.POST, instance=enquiry)
                if not form.is_valid():
                    response = self._page(self._enquiry(), update_form=form)
                    if form.stale:
                        response.status_code = 409
                    return response
                form.save()
                messages.success(request, _("Saved."))
            elif action == "note":
                form = self._note_form(request.POST)
                if not form.is_valid():
                    return self._page(enquiry, note_form=form)
                service.add_note(enquiry, request.user, form.cleaned_data["body"])
                messages.success(request, _("Added the note. It was not sent."))
            else:
                form = self._reply_form(enquiry, request.POST)
                if not form.is_valid():
                    return self._page(enquiry, reply_form=form)
                reply = service.queue_reply(
                    enquiry,
                    request.user,
                    form.cleaned_data["body"],
                    resolve=action == "reply_resolve",
                )
        if reply is not None:
            if service.deliver_reply(reply):
                sent = _("Sent the reply to %(email)s.")
                messages.success(request, sent % {"email": enquiry.from_email})
            else:
                messages.error(
                    request,
                    _(
                        "The reply was not sent. It is kept here, "
                        "marked as not sent. To try again, write the reply again."
                    ),
                )
        if not access.visible(self.tournament, self.staff).filter(pk=enquiry.pk).exists():
            return redirect(self.url("tournament:mail_enquiries"))  # handed to another league
        return redirect(self.url("tournament:mail_enquiry_detail", pk=enquiry.pk))


class EnquiryMailboxView(CapabilityRequiredMixin, TemplateView):
    """``/t/<slug>/mail/enquiries/mailbox/``: which mailbox the tournament reads (organizers).
    POST ``action=test`` signs in to the saved mailbox and says what happened; anything else
    saves the form."""

    template_name = "enquiries/mailbox.html"
    required_caps = Cap.TOURNAMENT_SETTINGS

    def _mailbox(self) -> EnquiryMailbox:
        stored = EnquiryMailbox.objects.filter(tournament=self.tournament).first()
        return stored or EnquiryMailbox(tournament=self.tournament)

    def _page(self, form=None):
        mailbox = self._mailbox()
        allowed = accounts_for(self.tournament.pk)
        selected = mailbox.address in allowed
        shared = live_readers(mailbox.address) if selected else []
        return self.render_to_response(
            self.get_context_data(
                form=form or EnquiryMailboxForm(instance=mailbox),
                mailbox=mailbox if selected else None,
                shared=[row for row in shared if row.tournament_id != self.tournament.pk],
                configured=bool(allowed),
                revoked=bool(mailbox.address) and not selected,
                who_sees=access.WHO_SEES,
            )
        )

    def get(self, request, *args, **kwargs):
        return self._page()

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "test":
            return self._test(request)
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            mailbox = self._mailbox()
            previous = mailbox.address
            form = EnquiryMailboxForm(request.POST, instance=mailbox)
            if not form.is_valid():
                response = self._page(form)
                if form.stale:
                    response.status_code = 409
                return response
            if mailbox.address != previous:
                mailbox.last_checked_at = None
                mailbox.last_fetched = mailbox.set_aside = 0
                mailbox.last_error = mailbox.set_aside_reason = ""
            form.save()
        messages.success(request, _("Saved the enquiry mailbox."))
        return redirect(self.url("tournament:mail_enquiry_mailbox"))

    def _test(self, request):
        """Sign in to the saved mailbox and count its unread e-mails. Nothing is stored and no
        e-mail is marked read."""
        mailbox = self._mailbox()
        account = accounts_for(self.tournament.pk).get(mailbox.address)
        if not mailbox.address:
            messages.error(request, _("Choose a mailbox and save first."))
        elif account is None:
            messages.error(request, _("This mailbox is unavailable for this tournament."))
        else:
            try:
                with imap.open_mailbox(account) as opened:
                    unread = len(opened.unread_uids())
            except imap.MailboxError as exc:
                failed = _("The test failed. %(reason)s")
                messages.error(request, failed % {"reason": shown_reason(str(exc))})
            else:
                messages.success(
                    request,
                    ngettext(
                        "The mailbox %(address)s answers. It holds %(count)s unread e-mail.",
                        "The mailbox %(address)s answers. It holds %(count)s unread e-mails.",
                        unread,
                    )
                    % {"address": mailbox.address, "count": unread},
                )
        return redirect(self.url("tournament:mail_enquiry_mailbox"))
