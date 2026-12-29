"""The site admins' pages for questions without a tournament: the list, and one question to
answer, hand to a tournament or delete."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView

from core.archive import TournamentArchived
from core.concurrency import FORM_STALE, Stale
from core.enquiries import access, site
from core.enquiries.forms import HandOverForm, MessageForm
from core.enquiries.models import Enquiry, EnquiryMessage
from core.shorturl import SiteAdminRequiredMixin

#: The most questions the list shows.
PAGE = 200


class QuestionListView(SiteAdminRequiredMixin, TemplateView):
    template_name = "enquiries/site_list.html"
    denied_message = _("Only site admins can read these questions.")

    def get_context_data(self, **kwargs):
        rows = access.without_tournament().order_by("-awaits_staff", "-last_message_at", "-pk")
        return super().get_context_data(
            questions=rows[:PAGE], total=rows.count(), page=PAGE, **kwargs
        )


def _writer(message) -> str:
    """Who wrote ``message``, for a sentence about it."""
    author = message.author if message else None
    return author.get_full_name() or author.email if author else gettext("Another site admin")


class QuestionDetailView(SiteAdminRequiredMixin, TemplateView):
    template_name = "enquiries/site_detail.html"
    denied_message = _("Only site admins can read these questions.")

    def _page(self, status=200, **forms):
        question = (
            access.without_tournament().select_related("asker").filter(pk=self.kwargs["pk"]).first()
        )
        if question is None:
            if self.request.method == "POST":
                return self._gone()
            raise Http404
        context = {
            "question": question,
            "thread": question.messages.select_related("author"),
            "reply_form": MessageForm(prefix="reply"),
            "hand_over_form": HandOverForm(prefix="hand"),
            # A refused page keeps its first token: only the newest version can go on.
            "token": self.request.POST.get("token") or site.page_token(question),
        }
        return self.render_to_response(self.get_context_data(**(context | forms)), status=status)

    def _gone(self):
        """What happened to a question somebody handed over or deleted since the page was opened,
        with the text the admin typed."""
        enquiry = Enquiry.objects.select_related("tournament").filter(pk=self.kwargs["pk"]).first()
        context = {
            "enquiry": enquiry,
            "draft": self.request.POST.get("reply-body") or self.request.POST.get("hand-note"),
        }
        if enquiry is not None:
            # The first staff note is the one ``site.hand_over`` writes.
            note = enquiry.messages.filter(kind=EnquiryMessage.Kind.NOTE).select_related("author")
            context["who"] = _writer(note.first())
            context["latest_url"] = reverse(
                "tournament:mail_enquiry_detail",
                kwargs={"slug": enquiry.tournament.slug, "pk": enquiry.pk},
            )
        return render(self.request, "enquiries/site_gone.html", context, status=409)

    def _stale_text(self) -> str:
        """Who answered meanwhile. The audit log has no entry of a question without a
        tournament, so ``Stale`` cannot say it."""
        reply = (
            EnquiryMessage.objects.filter(enquiry=self.kwargs["pk"], kind=EnquiryMessage.Kind.REPLY)
            .select_related("author")
            .last()
        )
        if reply is None:
            return FORM_STALE
        return gettext("%(who)s answered this question since you opened the page.") % {
            "who": _writer(reply)
        }

    def get(self, request, *args, **kwargs):
        return self._page()

    def post(self, request, *args, **kwargs):
        action = {
            "reply": self._reply,
            "hand_over": self._hand_over,
            "delete": self._delete,
        }.get(request.POST.get("action"))
        if action is None:
            return self._page()
        return action()

    def _back(self, done: bool, text: str):
        if not done:
            return self._gone()
        messages.success(self.request, text)
        return redirect("core:question_list")

    def _reply(self):
        form = MessageForm(self.request.POST, prefix="reply")
        if not form.is_valid():
            return self._page(reply_form=form)
        try:
            done = site.answer(
                self.kwargs["pk"], self.request.user, form.cleaned_data["body"], self.request.POST
            )
        except Stale:
            form.add_error(None, self._stale_text())
            return self._page(status=409, stale=True, reply_form=form)
        except site.SEND_ERRORS:
            form.add_error(None, gettext("The e-mail could not be sent. Try again later."))
            return self._page(reply_form=form)
        return self._back(done, gettext("Sent the answer."))

    def _hand_over(self):
        form = HandOverForm(self.request.POST, prefix="hand")
        if not form.is_valid():
            return self._page(hand_over_form=form)
        tournament = form.cleaned_data["tournament"]
        try:
            done = site.hand_over(
                self.kwargs["pk"],
                tournament,
                self.request.user,
                form.cleaned_data["note"],
                self.request.POST,
            )
        except Stale:
            form.add_error(None, self._stale_text())
            return self._page(status=409, stale=True, hand_over_form=form)
        except TournamentArchived as archived:
            form.add_error("tournament", str(archived))
            return self._page(status=423, hand_over_form=form)
        return self._back(
            done, gettext("Handed to %(tournament)s.") % {"tournament": tournament.name}
        )

    def _delete(self):
        try:
            done = site.delete(self.kwargs["pk"], self.request.POST)
        except Stale:
            return self._page(status=409, delete_error=self._stale_text())
        return self._back(done, gettext("Deleted the question."))
