"""Cvent system registration (Shape 7): the accepted volunteers of an international tournament
who need a RoboCup registration, the Cvent file for the slot manager, and the buttons that move
a case along. The rules are in ``core.people.registration``."""

from functools import cached_property
from uuid import uuid4

from django.contrib import messages
from django.http import HttpResponse
from django.shortcuts import redirect
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import RoleRequiredMixin
from core.people.cvent_export import cvent_file, person_league
from core.people.models import Person
from core.people.registration import (
    add,
    asked_or_added,
    case_rows,
    confirm_sent,
    mark_registered,
    not_asking,
    remove,
    symposium_people,
    works_cases,
)
from core.people.registration_models import RegistrationCase
from core.web.nav import safe_next_url

State = RegistrationCase.State


def _int(value) -> int | None:
    try:
        return int(value)
    except TypeError, ValueError:
        return None


class CventCasesGate(RoleRequiredMixin):
    """The international side of an international tournament: the junior execs and the
    international approvers (``core.people.registration.works_cases``). The LOC does not."""

    required_role = "the junior execs and the international approvers"

    @cached_property
    def _works_cases(self) -> bool:
        return self.request.user.is_active and works_cases(self.request.user, self.tournament)

    def ensure_visible(self, request):
        # Group membership opens these two views, not the rest of a private tournament.
        if not self._works_cases:
            super().ensure_visible(request)

    def has_required_role(self, user, tournament) -> bool:
        return self._works_cases

    @property
    def file_key(self) -> str:
        return f"cvent_downloads:{self.tournament.pk}"

    def reserve_download(self) -> str:
        """Pair the download link and the confirmation on this page. A CSV attachment
        leaves the page in place, so the two must share an id before the download."""
        files = self.request.session.get(self.file_key, {})
        download_id = uuid4().hex
        files[download_id] = None
        # Bound the session even when pages or downloaded files are abandoned.
        if len(files) > 20:
            del files[next(iter(files))]
        self.request.session[self.file_key] = files
        return download_id


class RegistrationView(TournamentLockedPostMixin, CventCasesGate, TemplateView):
    """``people/registration/``: the cases with their state, the accepted volunteers to add, the
    Cvent file to download and the button that records it went to the slot manager."""

    template_name = "people/registration.html"

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        download_id = self.reserve_download()
        rows = case_rows(tournament)
        open_ids = {row.person.pk for row in rows if row.state != State.REGISTERED}
        requested = {row.person.pk for row in rows if row.state == State.REQUESTED}
        downloads = []
        for key, downloaded in reversed(self.request.session[self.file_key].items()):
            if not downloaded:
                continue
            in_file = set(downloaded["ids"])
            downloads.append(
                {
                    "download_id": key,
                    "name": downloaded["name"],
                    "file_count": len(in_file),
                    "file_requested": len(in_file & requested),
                    "file_changed": not open_ids <= in_file,
                }
            )
        return super().get_context_data(
            download_id=download_id,
            downloads=downloads,
            rows=[(row, person_league(row.person)) for row in rows],
            open_count=len(open_ids),
            symposium=list(symposium_people(tournament)),
            addable=[(p.pk, p.full_name) for p in not_asking(tournament)],
            **kwargs,
        )

    def locked_post(self, request, *args, **kwargs):
        tournament = self.tournament
        post = request.POST
        action = post.get("action")
        back = redirect(safe_next_url(request) or self.url("tournament:registration"))
        if action == "sent":
            files = request.session.get(self.file_key, {})
            download_id = post.get("download_id")
            if not files.get(download_id):
                messages.error(request, "Download the Cvent file first.")
                return back
            downloaded = files.pop(download_id)
            request.session[self.file_key] = files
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


class RegistrationExportView(CventCasesGate, View):
    """``people/registration/export/``: the Cvent file. Downloading it changes no case; the
    session keeps who it lists, for the button that records it was sent."""

    def get(self, request, *args, **kwargs):
        download_id = request.GET.get("download_id") or self.reserve_download()
        files = request.session.get(self.file_key, {})
        if download_id not in files or files[download_id] is not None:
            messages.error(request, "This download link has expired. Use the new link below.")
            return redirect(self.url("tournament:registration"))
        name, content, ids = cvent_file(self.tournament)
        files[download_id] = {"ids": ids, "name": name}
        request.session[self.file_key] = files
        response = HttpResponse(content, content_type="text/csv; charset=utf-8")
        response["Content-Disposition"] = f'attachment; filename="{name}"'
        return response
