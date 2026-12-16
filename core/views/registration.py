"""Cvent system registration (Shape 7): the accepted volunteers of an international tournament
who need a RoboCup registration, the Cvent file for the slot manager, and the buttons that move
a case along. The rules are in ``core.people.registration``."""

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.people.cvent_export import cvent_file, person_league
from core.people.models import Person
from core.people.registration import (
    WORKS_CASES,
    add,
    asked_or_added,
    case_rows,
    confirm_sent,
    mark_registered,
    not_asking,
    offered,
    remove,
    symposium_people,
)
from core.people.registration_models import RegistrationCase
from core.web.nav import safe_next_url

State = RegistrationCase.State


def _int(value) -> int | None:
    try:
        return int(value)
    except TypeError, ValueError:
        return None


class _RegistrationMixin(CapabilityRequiredMixin):
    required_caps = WORKS_CASES

    @property
    def file_key(self) -> str:
        """Where the session keeps the last Cvent file downloaded: ``{"ids", "at"}``. Recording
        "sent" sends exactly those people, never someone who joined the list after it."""
        return f"cvent_file:{self.tournament.pk}"


class RegistrationView(TournamentLockedPostMixin, _RegistrationMixin, TemplateView):
    """``people/registration/``: the cases with their state, the accepted volunteers to add, the
    Cvent file to download and the button that records it went to the slot manager."""

    template_name = "people/registration.html"

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        context = {"offered": offered(tournament)}
        if context["offered"]:
            rows = case_rows(tournament)
            open_ids = {row.person.pk for row in rows if row.state != State.REGISTERED}
            requested = {row.person.pk for row in rows if row.state == State.REQUESTED}
            downloaded = self.request.session.get(self.file_key)
            if downloaded:
                in_file = set(downloaded["ids"])
                context.update(
                    file_at=parse_datetime(downloaded["at"]),
                    file_count=len(in_file),
                    file_requested=len(in_file & requested),
                    file_changed=bool(open_ids - in_file),
                )
            context.update(
                rows=[(row, person_league(row.person)) for row in rows],
                open_count=len(open_ids),
                symposium=list(symposium_people(tournament)),
                addable=[(p.pk, p.full_name) for p in not_asking(tournament)],
            )
        return super().get_context_data(**context, **kwargs)

    def locked_post(self, request, *args, **kwargs):
        tournament = self.tournament
        post = request.POST
        action = post.get("action")
        back = redirect(safe_next_url(request) or self.url("tournament:registration"))
        if not offered(tournament):
            messages.error(request, "Only an international tournament registers volunteers.")
            return back
        if action == "sent":
            downloaded = request.session.pop(self.file_key, None)
            if not downloaded:
                messages.error(request, "Download the Cvent file first.")
                return back
            changed = confirm_sent(tournament, downloaded["ids"], request.user)
            noun = "volunteer" if changed == 1 else "volunteers"
            messages.success(request, f"Recorded {changed} {noun} as sent to the slot manager.")
            return back
        person = Person.objects.filter(
            tournament=tournament, status=Person.Status.APPROVED, pk=_int(post.get("person"))
        ).first()
        if person is None:
            messages.error(request, "Pick an accepted volunteer.")
            return back
        name = person.full_name
        if action == "add":
            if add(person, request.user):
                messages.success(request, f"Added {name} to the registrations.")
            else:
                messages.info(request, f"{name} is on the list already.")
        elif action == "remove":
            if remove(person):
                messages.success(request, f"Took {name} off the registrations.")
            else:
                messages.error(request, f"{name} asked for it, or the case moved on already.")
        elif action == "registered":
            if not asked_or_added(person):
                messages.error(request, f"{name} is not on the list.")
                return back
            changed, sent = mark_registered(person, request.user)
            if changed and sent:
                messages.success(request, f"{name} is registered and got the e-mail.")
            elif changed:
                messages.warning(
                    request, f"{name} is registered, but the e-mail could not be sent."
                )
            else:
                messages.info(request, f"{name} is registered already.")
        else:
            messages.error(request, "Nothing to record.")
        return back


class RegistrationExportView(_RegistrationMixin, View):
    """``people/registration/export/``: the Cvent file. Downloading it changes no case; the
    session keeps who it lists, for the button that records it was sent."""

    def get(self, request, *args, **kwargs):
        if not offered(self.tournament):
            messages.error(request, "Only an international tournament registers volunteers.")
            return redirect(self.url("tournament:registration"))
        name, content, ids = cvent_file(self.tournament)
        request.session[self.file_key] = {"ids": ids, "at": timezone.now().isoformat()}
        response = HttpResponse(content, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response
