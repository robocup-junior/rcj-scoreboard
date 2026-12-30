"""RoboCup registration (Shape 7) of an international event's accepted volunteers: the organizers
work Cvent (the file to upload, the list that comes back, reminders and problems). The local
volunteers are not here: the LOC registers them outside the scoreboard. The rules are in ``core.people.registration``."""

from functools import cached_property
from uuid import uuid4

from django.contrib import messages
from django.db import transaction
from django.db.models import prefetch_related_objects
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.dateparse import parse_date
from django.views import View
from django.views.generic import TemplateView

from core.concurrency import Stale, posted_token_matches
from core.ids import parse_pk as _int
from core.mail.volunteer_texts import address
from core.mixins import RoleRequiredMixin, TournamentLockedPostMixin
from core.models.hours import tournament_tz
from core.people.cvent_export import cvent_file
from core.people.group_sport import GENERAL
from core.people.groups import NO_GROUP_LABEL, NONE, general_volunteers
from core.people.models import Person
from core.people.registration import (
    NotReadable,
    case_of,
    case_rows,
    case_token,
    confirm_sent,
    give_time,
    leagues_of,
    local_volunteer,
    mark_registered,
    read_registered,
    remind,
    resend_registered,
    set_state,
    symposium_people,
    today_at,
    unsent,
    works_cases,
)
from core.people.registration_models import RegistrationCase
from core.views.application_panels import mark_steps
from core.views.applications import NOT_GIVEN, REGION_CHOICES
from core.web.nav import safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)

State = RegistrationCase.State
PILLS = {
    State.REQUESTED: "mute",
    State.SENT: "accent",
    State.REGISTERED: "ok",
    State.PROBLEM: "danger",
    State.NOT_NEEDED: "mute",
}
MAX_LIST_BYTES = 5 * 1024 * 1024
#: The actions that write over what the row showed, so its page must be up to date.
CHECKED = ("reset", "not_needed", "more_time")
LETTER_CHOICES = {"asked": "Asked for one", "no": "Not asked"}
#: The tables' tick boxes: who registers in Cvent, and the local volunteers.
TICKS = "cvent_people"


def page_leagues(person) -> dict[str, str]:
    """``{filter value: name}`` of what ``person`` works in, short ("Rescue Line"); the Cvent file
    has the full names."""
    if found := leagues_of(person):
        return found
    if person.general_volunteer:
        return {GENERAL: general_volunteers()}
    return {NONE: NO_GROUP_LABEL}


def _state_notes(row, email_failed: bool, zone) -> list[str]:
    """What the list says under the state of ``row`` (a ``CaseRow``), the most urgent first. The
    row shows the first; a pop-up has them all."""
    case, notes = row.case, []

    def day(moment) -> str:
        return f"{timezone.localtime(moment, zone):%-d %b}"

    if row.overdue:
        notes.append("Past the deadline")
    if email_failed:
        notes.append("Email not sent")
    if row.state == State.NOT_NEEDED and row.person.travelling_with_team:
        notes.append(f"Registers with {row.person.team_name or 'their team'}")
    if case and row.state == State.REGISTERED and case.registered_at:
        notes.append(f"on {day(case.registered_at)}")
    if case and not row.settled:
        if case.due_on:
            notes.append(f"More time: {case.due_on:%-d %b}")
        if case.reminded_at and case.reminded_at != case.sent_at:
            notes.append(f"Reminded {day(case.reminded_at)}")
        if row.state == State.SENT and case.sent_at:
            notes.append(f"since {day(case.sent_at)}")
    return notes


def _report(request, sent: str, failed: str):
    """Tell ``request`` whether the e-mail went out, once it went: after the commit
    (``core.people.registration`` sends it then), before the response stores the messages."""

    def report(went: bool) -> None:
        if went:
            messages.success(request, sent)
        else:
            messages.warning(request, failed)

    return report


class RegistrationGate(RoleRequiredMixin):
    """The organizers of an international event."""

    required_role = "the organizers of an international tournament"

    @cached_property
    def cvent(self) -> bool:
        return works_cases(self.staff, self.tournament)

    @property
    def file_key(self) -> str:
        return f"cvent_downloads:{self.tournament.pk}"

    def has_required_role(self, user, tournament) -> bool:
        return self.cvent


def reserve_download(view) -> str:
    """Pair the download link and the confirmation on this page. A CSV attachment
    leaves the page in place, so the two must share an id before the download."""
    files = view.request.session.get(view.file_key, {})
    download_id = uuid4().hex
    # Bound the session even when pages or downloaded files are abandoned. A page nobody downloaded
    # from goes first: each change of the filter loads one.
    if len(files) >= 20:
        del files[next((key for key, file in files.items() if file is None), next(iter(files)))]
    files[download_id] = None
    view.request.session[view.file_key] = files
    return download_id


class RegistrationView(TournamentLockedPostMixin, RegistrationGate, TemplateView):
    """``people/registration/``: the volunteers who register in Cvent with their state, the file,
    the list that comes back and the reminder. Problems come first."""

    rechecks_rights = True
    rights_read = ("cvent",)
    template_name = "people/registration.html"

    def get_context_data(self, **kwargs):
        rows = case_rows(self.tournament)
        for row in rows:
            row.person.leagues = page_leagues(row.person)
            row.person.league_words = ", ".join(row.person.leagues.values())
            row.person.pill = PILLS[row.state]
            row.person.region_words = (
                row.person.get_region_display() or getattr(row.person.country, "name", "") or ""
            )
        shown = self._filtered(rows, kwargs)
        shown.sort(key=lambda row: row.state != State.PROBLEM)
        kwargs["rows"] = shown
        kwargs["unsent"] = not_sent = unsent(self.tournament, rows)
        zone = tournament_tz(self.tournament)
        for row in shown:
            row.person.state_notes = _state_notes(row, row.person.pk in not_sent, zone)
        kwargs.update(self._cvent_context(rows))
        return super().get_context_data(**kwargs)

    def _filtered(self, rows, context) -> list:
        """The ``rows`` the saved filter leaves; ``context`` gets what the bar needs."""
        leagues = {key: name for row in rows for key, name in row.person.leagues.items()}
        choices = [
            ("league", "League", dict(sorted(leagues.items(), key=lambda item: item[1]))),
            ("region", "Region", REGION_CHOICES),
            ("state", "Status", {state.value: state.label for state in State}),
        ]
        if self.tournament.visa_letters_offered:
            choices.insert(2, ("letter", "Visa letter", LETTER_CHOICES))
        spec = FilterSpec(
            key="registration",
            fields={
                "q": clean_text,
                **{name: multi_cleaner(set(texts)) for name, _label, texts in choices},
            },
            multi=frozenset(name for name, _label, _texts in choices),
        )
        state = resolve_filters(self.request, self.tournament, spec)
        shown = [row for row in rows if self._matches(row, state.values)]
        context.update(
            filter_bar_context(
                spec,
                state,
                shown=len(shown),
                total=len(rows),
                noun="volunteer",
                q_label="Name or email",
                choices=tuple(choices),
                league_field=None,
            ),
            filters=[
                (name, label, list(texts.items()), state.values.get(name, ()))
                for name, label, texts in choices
            ],
        )
        return shown

    @staticmethod
    def _matches(row, values) -> bool:
        """Name or email contains ``q``; each picked list matches when any of its values does."""
        person = row.person
        words = f"{person.full_name} {person.email} {address(person)}".casefold()
        if "q" in values and values["q"].casefold() not in words:
            return False
        found = {
            "league": set(person.leagues),
            "region": {person.region or NOT_GIVEN},
            "letter": {"asked" if person.visa_letter else "no"},
            "state": {row.state},
        }
        return all(found[name] & set(picked) for name, picked in values.items() if name != "q")

    def _cvent_context(self, rows) -> dict:
        listed = {row.person.pk for row in rows if row.in_file}
        letters = {row.person.pk for row in rows if row.in_file and row.letter_waits}
        starting = letters | {row.person.pk for row in rows if row.state == State.REQUESTED}
        download_id = reserve_download(self)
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
                    "file_requested": len(in_file & starting),
                    "file_changed": bool(letters - set(downloaded["letters"]))
                    or not listed <= in_file,
                }
            )
        overdue = [row for row in rows if row.overdue]
        prefetch_related_objects([row.person for row in overdue], "application_decisions")
        for row in overdue:
            mark_steps(self.request.user, self.tournament, self.staff, row.person)
        return {
            "download_id": download_id,
            "downloads": downloads,
            "overdue": overdue,
            "counts": [
                (state.label, PILLS[state], sum(row.state == state for row in rows))
                for state in State
            ],
            "in_cvent": sum(row.state == State.SENT for row in rows),
            "symposium": list(symposium_people(self.tournament)),
        }

    def locked_post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action in ("sent", "import", "remind_all"):
            getattr(self, f"_{action}")(request)
        elif action in ("registered_many", "remind_many"):
            self._many(request, action)
        elif refused := self._one(request, action):
            return refused
        return redirect(safe_next_url(request) or self.url("tournament:registration"))

    def _sent(self, request):
        files = request.session.get(self.file_key, {})
        download_id = request.POST.get("download_id")
        if not files.get(download_id):
            messages.error(request, "Download the Cvent file first.")
            return
        downloaded = files.pop(download_id)
        request.session[self.file_key] = files
        changed = confirm_sent(
            self.tournament, downloaded["ids"], downloaded["letters"], request.user
        )
        noun = "volunteer" if changed == 1 else "volunteers"
        messages.success(
            request, f"Recorded {changed} {noun} as in Cvent. New ones get “Register in Cvent”."
        )

    def _import(self, request):
        upload = request.FILES.get("list")
        if upload is None or upload.size > MAX_LIST_BYTES:
            messages.error(request, "Choose the list from Cvent, a CSV file of at most 5 MB.")
            return
        failed = []
        try:
            done = read_registered(
                self.tournament,
                upload.read(),
                request.user,
                lambda went: None if went else failed.append(1),
            )
        except NotReadable as exc:
            messages.error(request, str(exc))
            return
        messages.success(
            request, f"{len(done.registered)} newly registered, {done.already} already were."
        )
        if done.problems:
            names = ", ".join(person.full_name for person in done.problems)
            messages.warning(request, f"To check, marked as a problem: {names}.")
        if done.left:
            others = ", ".join(f"{status} ({count})" for status, count in done.left.items())
            messages.info(request, f"Left as they were, not registered in Cvent: {others}.")
        if done.unknown:
            messages.warning(
                request, f"In the list but no accepted volunteer here: {', '.join(done.unknown)}."
            )

    def _remind_all(self, request):
        queued = remind(self.tournament)
        messages.success(request, f"Queued {queued} reminder{'' if queued == 1 else 's'}.")

    def _many(self, request, action):
        """Mark the ticked volunteers registered, or remind them."""
        ticked = {_int(value) for value in request.POST.getlist(TICKS)}
        people = [row.person for row in case_rows(self.tournament) if row.person.pk in ticked]
        if not people:
            messages.error(request, "Select at least one volunteer.")
            return
        if action == "remind_many":
            queued = remind(self.tournament, people)
            messages.success(request, f"Queued {queued} reminder{'' if queued == 1 else 's'}.")
            if left := len(people) - queued:
                messages.info(
                    request,
                    f"No reminder to {left}: they are not in Cvent, there is no deadline, or one "
                    "went out today.",
                )
            return
        failed = []

        def told(person):
            return lambda went: None if went else failed.append(person.full_name)

        done = sum(mark_registered(person, request.user, told(person)) for person in people)

        def report():
            messages.success(
                request, f"Marked {done} volunteer{'' if done == 1 else 's'} registered."
            )
            if failed:
                messages.warning(
                    request,
                    f"The email could not be sent to {', '.join(failed)}. Use Send again.",
                )

        transaction.on_commit(report)  # after the emails, which go out then

    def _one(self, request, action):
        """One volunteer's row; the page again, with a 409, when their case changed since."""
        person = Person.objects.filter(
            tournament=self.tournament,
            status=Person.Status.APPROVED,
            pk=_int(request.POST.get("person")),
        ).first()
        if person is None:
            messages.error(request, "Pick an accepted volunteer.")
            return None
        name, case = person.full_name, case_of(person)
        if action in CHECKED and not posted_token_matches(case_token(case), request.POST):
            context = self.get_context_data(stale=Stale(case or person))
            return self.render_to_response(context, status=409)
        if local_volunteer(person):
            messages.error(request, f"The LOC registers {name}.")
        elif action == "registered":
            report = _report(
                request,
                f"{name} is registered and got the email.",
                f"{name} is registered, but the email could not be sent. Use Send again.",
            )
            if not mark_registered(person, request.user, report):
                messages.info(request, f"{name} is registered already.")
        elif action == "resend":
            report = _report(
                request, f"{name} got the email.", f"The email to {name} could not be sent."
            )
            if not resend_registered(person, report):
                messages.info(request, f"{name} is not registered, or the email went out.")
        elif action == "reset":
            set_state(person, State.REQUESTED, request.user)
            messages.success(request, f"{name} is back to Not started.")
        elif action == "not_needed":
            set_state(person, State.NOT_NEEDED, request.user)
            messages.success(request, f"{name} needs no registration.")
        elif action == "remind":
            if remind(self.tournament, [person]):
                messages.success(request, f"Queued a reminder to {name}.")
            else:
                messages.info(
                    request,
                    f"No reminder to {name}: they are not in Cvent, there is no deadline, or one "
                    "went out today.",
                )
        elif action == "more_time":
            try:
                day = parse_date(request.POST.get("due_on") or "")
            except ValueError:
                day = None
            if day is None or day < today_at(self.tournament):
                messages.error(request, "Choose a day from today on.")
                return None
            give_time(person, day)
            messages.success(request, f"{name} can register until {day:%-d %B %Y}.")
        else:
            messages.error(request, "Nothing to record.")
        return None


class RegistrationExportView(RegistrationGate, View):
    """``people/registration/export/``: the Cvent file. Downloading it changes no case; the
    session keeps who it lists, for the button that records it was sent."""

    def get(self, request, *args, **kwargs):
        download_id = request.GET.get("download_id") or reserve_download(self)
        files = request.session.get(self.file_key, {})
        if download_id not in files or files[download_id] is not None:
            messages.error(request, "This download link has expired. Use the new link below.")
            return redirect(self.url("tournament:registration"))
        name, content, ids, letters = cvent_file(self.tournament)
        files[download_id] = {"ids": ids, "letters": letters, "name": name}
        request.session[self.file_key] = files
        from core.csv_io import csv_response

        return csv_response(content, name)
