"""Visa letters: the page where the organizers upload a visa invitation letter for each accepted
volunteer who asked for one, and the letter as a private download. The rules are in
``core.people.visa_letters``."""

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.views import View
from django.views.generic import TemplateView

from core.concurrency import FORM_STALE, Stale, posted_token_matches
from core.forms.visa_letter import VisaLetterForm
from core.mixins import OwnRecordVisibleMixin, RoleRequiredMixin, TournamentLockedPostMixin
from core.people.models import Person
from core.people.registration import offered
from core.people.visa_letters import (
    MAX_FILE_MB,
    kept_letters,
    letter_of,
    letter_rows,
    letter_token,
    organizers_send,
    own_letter,
    remove,
    remove_kept,
    resend,
    upload,
)
from core.people.visa_models import VisaLetter
from core.roles import Cap
from core.views.registration import _int, _report
from documents.file_serving import serve_file


class VisaLettersView(TournamentLockedPostMixin, RoleRequiredMixin, TemplateView):
    """``people/visa-letters/``: the letters to send, for those who manage all volunteers of an
    international tournament. Once the organizers no longer send them (Cvent does, or the
    tournament is not international any more), the page only says so, with the letters uploaded
    before, to remove; the sidebar links here while there are any."""

    required_role = "the organizers"  # not translated: a key
    template_name = "people/visa_letters.html"

    def has_required_role(self, user, tournament) -> bool:
        return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps() and (
            offered(tournament) or self._letters_left(tournament)
        )

    @staticmethod
    def _letters_left(tournament) -> bool:
        return VisaLetter.objects.filter(tournament=tournament).exists()

    def permission_denied_message(self) -> str:
        if not offered(self.tournament):
            return _("Only an international tournament has visa letters.")
        return super().permission_denied_message()

    def get_context_data(self, **kwargs):
        sends = organizers_send(self.tournament)
        rows = [row for row in letter_rows(self.tournament) if sends or row.letter]
        return super().get_context_data(
            sends=sends,
            international=offered(self.tournament),
            rows=rows,
            kept=kept_letters(self.tournament),
            to_send=sum(row.to_send for row in rows),
            max_mb=MAX_FILE_MB,
            **kwargs,
        )

    def locked_post(self, request, *args, **kwargs):
        back = redirect(self.url("tournament:visa_letters"))
        action = request.POST.get("action")
        if action == "remove_kept":
            if name := remove_kept(self.tournament, _int(request.POST.get("letter"))):
                messages.success(request, _("Removed the letter of %(name)s.") % {"name": name})
                return self._after_removal(back)
            messages.info(request, _("This letter is not there any more."))
            return back
        people = Person.objects.filter(tournament=self.tournament)
        if action != "remove":  # a letter can go whatever became of the application
            people = people.filter(status=Person.Status.APPROVED)
        person = people.filter(pk=_int(request.POST.get("person"))).first()
        if person is None:
            messages.error(request, _("Pick an accepted volunteer."))
            return back
        name = person.full_name
        named = {"name": name}
        if not posted_token_matches(letter_token(person), request.POST):
            letter = letter_of(person)
            context = {
                # The request or the address may have changed, not the letter: name both.
                "error": Stale(letter, person) if letter else FORM_STALE,
                "latest_url": back.url,
                "settings": {_("Volunteer"): name},
            }
            return render(request, "crud/conflict.html", context, status=409)
        if action in ("upload", "resend") and not organizers_send(self.tournament):
            messages.error(request, _("The organizers do not send the visa letters here."))
        elif action == "upload":
            form = VisaLetterForm(request.POST, request.FILES)
            if not form.is_valid():
                messages.error(request, f"{name}: {form.errors['letter'][0]}")
                return back
            report = _report(
                request,
                _("%(name)s has the letter and got the e-mail.") % named,
                _("%(name)s has the letter, but the e-mail could not be sent. Use Send again.")
                % named,
            )
            try:
                upload(person, form.cleaned_data["letter"], report)
            except ValidationError as exc:
                messages.error(request, f"{name}: {exc.message}")
        elif action == "resend":
            report = _report(
                request,
                _("%(name)s got the e-mail.") % named,
                _("The e-mail to %(name)s could not be sent.") % named,
            )
            if not resend(person, report):
                messages.info(
                    request,
                    _("%(name)s has no letter they can open, or the e-mail went out.") % named,
                )
        elif action == "remove":
            if remove(person):
                messages.success(request, _("Removed the letter of %(name)s.") % named)
                return self._after_removal(back)
            messages.info(request, _("%(name)s has no letter.") % named)
        else:
            messages.error(request, _("Nothing to record."))
        return back

    def _after_removal(self, back):
        if offered(self.tournament) or self._letters_left(self.tournament):
            return back
        return redirect(self.url("tournament:people"))  # nothing is left here


class VisaLetterFileView(OwnRecordVisibleMixin, View):
    """``volunteer/visa-letter/<file_pk>/``: one letter, for the volunteer's account it was
    sent to and those who manage all volunteers only (a 404 for everyone else); never a public
    media address."""

    def get(self, request, *args, **kwargs):
        letter = (
            VisaLetter.objects.filter(pk=kwargs["file_pk"], tournament=self.tournament)
            .select_related("person")
            .first()
        )
        if letter is None:
            raise Http404
        person = letter.person  # None once the application is deleted
        own = person is not None and person.user_id == request.user.pk and bool(own_letter(person))
        if not own and Cap.TOURNAMENT_VOLUNTEERS_MANAGE not in self.staff.caps():
            raise Http404
        try:
            file = letter.file.open("rb")
        except FileNotFoundError as exc:
            raise Http404("The file is missing from storage.") from exc  # not translated
        return serve_file(request, file, letter.file.name, letter.original_name)
