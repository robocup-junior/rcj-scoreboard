"""The site admins' pages for questions without a tournament: the list, and one question to
answer, hand to a tournament or delete."""

from django.contrib import messages
from django.http import Http404
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.enquiries import access, site
from core.enquiries.forms import HandOverForm, MessageForm
from core.shorturl import SiteAdminRequiredMixin

#: The most questions the list shows.
PAGE = 200


class QuestionListView(SiteAdminRequiredMixin, TemplateView):
    template_name = "enquiries/site_list.html"
    denied_message = "Only site admins can read these questions."

    def get_context_data(self, **kwargs):
        rows = access.without_tournament().order_by("-awaits_staff", "-last_message_at", "-pk")
        return super().get_context_data(
            questions=rows[:PAGE], total=rows.count(), page=PAGE, **kwargs
        )


class QuestionDetailView(SiteAdminRequiredMixin, TemplateView):
    template_name = "enquiries/site_detail.html"
    denied_message = "Only site admins can read these questions."

    def _page(self, **forms):
        question = (
            access.without_tournament().select_related("asker").filter(pk=self.kwargs["pk"]).first()
        )
        if question is None:
            raise Http404
        context = {
            "question": question,
            "thread": question.messages.select_related("author"),
            "reply_form": MessageForm(prefix="reply"),
            "hand_over_form": HandOverForm(prefix="hand"),
        }
        return self.render_to_response(self.get_context_data(**(context | forms)))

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
        if done:
            messages.success(self.request, text)
        else:
            messages.info(self.request, "Someone else already handed over or deleted it.")
        return redirect("core:question_list")

    def _reply(self):
        form = MessageForm(self.request.POST, prefix="reply")
        if not form.is_valid():
            return self._page(reply_form=form)
        try:
            done = site.answer(self.kwargs["pk"], self.request.user, form.cleaned_data["body"])
        except site.SEND_ERRORS:
            form.add_error(None, "The e-mail could not be sent. Try again later.")
            return self._page(reply_form=form)
        return self._back(done, "Sent the answer.")

    def _hand_over(self):
        form = HandOverForm(self.request.POST, prefix="hand")
        if not form.is_valid():
            return self._page(hand_over_form=form)
        tournament = form.cleaned_data["tournament"]
        done = site.hand_over(
            self.kwargs["pk"], tournament, self.request.user, form.cleaned_data["note"]
        )
        return self._back(done, f"Handed to {tournament.name}.")

    def _delete(self):
        return self._back(site.delete(self.kwargs["pk"]), "Deleted the question.")
