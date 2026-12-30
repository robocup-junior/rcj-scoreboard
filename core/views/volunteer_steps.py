"""The steps a volunteer takes in their own application (``core.people.approval``, seat
``volunteer``): they answer a decider's question or withdraw."""

from django.contrib import messages
from django.db import transaction
from django.shortcuts import redirect
from django.utils.translation import gettext as _

from core.mail.volunteer_texts import send_now
from core.mixins import TournamentLockedPostMixin
from core.people.answers import plain_text
from core.people.approval import VOLUNTEER, Refused, answer_question
from core.people.withdraw import withdraw
from core.views.volunteer_sections import VolunteerSectionView

ANSWER_MAX = 2000


def _send_after(mails) -> None:
    """Send ``mails`` once the step is saved, so no send holds the tournament lock."""
    transaction.on_commit(lambda: [send_now(mail) for mail in mails])


class _StepView(TournamentLockedPostMixin, VolunteerSectionView):
    """One step, taken under the tournament lock. Its mails go out once it is saved."""

    def locked_post(self, request, *args, **kwargs):
        person = (
            self.tournament.people.select_for_update(no_key=True, of=("self",))
            .filter(user=request.user)
            .first()
        )
        if person is None:
            return self.back()
        person.tournament = self.tournament
        try:
            self.take(request, person)
        except Refused:
            messages.info(
                request, _("This changed since you opened the page, so nothing was saved.")
            )
        return redirect("tournament:volunteer_form", slug=self.tournament.slug)


class VolunteerAnswerView(_StepView):
    """``volunteer/answer/``: the answer goes back to whoever decides the application."""

    section = "question"

    def take(self, request, person):
        answer = plain_text(request.POST.get("answer"), ANSWER_MAX)
        if not answer:
            messages.error(request, _("Write your answer first."))
            return
        answer_question(person, by=request.user, note=answer)
        messages.success(request, _("Thank you. Your answer went to the organizers."))


class VolunteerWithdrawView(_StepView):
    """``volunteer/withdraw/``: at any step until they have helped."""

    section = "withdraw"

    def take(self, request, person):
        _send_after([withdraw(person, seat=VOLUNTEER, actor=request.user)])
        messages.success(request, _("You have withdrawn. Thank you for telling us."))
