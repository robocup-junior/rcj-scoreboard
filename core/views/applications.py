"""The Volunteer applications page (People): the tabs over the applications the caller may read
(``core.people.applications``), each its own URL (:func:`application_tabs`). Organizers and the LOC
see every tab: their Waiting is two tabs, To vet and With a league committee. An international
tournament also has Acceptance emails. A league committee sees Waiting and Accepted. The
decisions are ``core.views.application_decide``.

An approval accepts the volunteer into a group: a league or General Volunteers. Their roles come
later, on the Groups page. An accepted person whose application was updated (Ruling G) is marked on
the Accepted tab and settled on the person's page (``core.views.person_page``).
"""

from functools import cached_property, partial

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect
from django.views.generic import TemplateView, View

from core.archive import lock_tournament
from core.calendar.hours import availability_days, day_label
from core.i18n.content import other_languages
from core.mail.volunteer_texts import Purpose, acceptance_mails, address, editable_text
from core.mixins import RoleRequiredMixin
from core.models import League
from core.people.applications import (
    APPLICATION_TABS,
    APPLICATIONS_LIST,
    decidable_applications,
    decidable_count,
)
from core.people.approval import rights_changed_message
from core.people.approval_models import ApprovalMode
from core.people.approvers import notice_handlers, on_loc, viewer_rights
from core.people.availability import availability_lines, day_picks, whole_day_hours
from core.people.comments import add_comment
from core.people.drafts import unsent_drafts
from core.people.group_sport import committees_accept
from core.people.groups import GroupRights, group_label
from core.people.models import REFEREE_WISH, VOLUNTEER_WISH, Person
from core.people.next_steps import after_acceptance
from core.people.referee_answers import answer_names, describe, may_see_answers
from core.people.rejection_notice import (
    NoticeNotSent,
    open_rejection_notices,
    send_rejection_notice,
    skip_rejection_notice,
)
from core.people.retract import application_email, markers_by_email
from core.people.role_tokens import GENERAL_GROUP_LABEL
from core.people.slot_manager import SlotManagerNoticeMixin
from core.people.todo import open_count
from core.people.updates import change_line
from core.people.wish_groups import preferred_leagues, wish_groups
from core.regions import NOT_LISTED, home_region_choices, region_choices
from core.roles import SPORTS_ORDERED, Cap, Sport
from core.scopes import staff_snapshot
from core.views.application_decide import _ApplicationDeciderMixin
from core.views.application_panels import mark_rows
from core.web.nav import safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from core.web.ui import tab_items
from documents.review_offers import offer_labels
from soccer.models import Referee

#: The Journey filter: the "I don't know yet" ticks (``Person.arrival_unknown``).
TRAVEL_CHOICES = {
    "arrival_unknown": "Arrival not known yet",
    "departure_unknown": "Departure not known yet",
}

#: Who of the Accepted lists: people who applied, and people an organizer added who sent a
#: change since.
ACCEPTED_LISTED = (
    Q(applied_at__isnull=False) | Q(wishes_changed_at__isnull=False) | ~Q(application_decided={})
)
#: The tabs a league committee sees; organizers and the LOC see them all.
COMMITTEE_TABS = ("waiting", "approved")
#: The tabs only an international tournament has.
INTERNATIONAL_TABS = ("emails",)


def missing_tabs(tournament) -> set[str]:
    """The tabs of a step ``tournament`` does not have."""
    missing = set() if is_international(tournament) else set(INTERNATIONAL_TABS)
    return missing if committees_accept(tournament) else missing | {"committee"}


def tab_people(tab, *, committee) -> Q:
    """Whom ``tab`` lists, before the reader's own rights. ``committee``: the reader is only on a
    league committee, whose Accepted also has those whose acceptance email is not sent yet."""
    S = Person.Status
    applied, chosen = Q(status=S.APPLIED), Q(chosen_at__isnull=False)
    accepted = Q(status=S.APPROVED) & ACCEPTED_LISTED
    if committee:
        waiting, accepted = applied & ~chosen, accepted | (applied & chosen)
    else:
        waiting = applied & ~chosen & Q(group_league=None)
    return {
        "waiting": waiting,
        "committee": applied & ~chosen & Q(group_league__isnull=False),
        "emails": applied & chosen,
        "waitlist": Q(status=S.WAITLISTED),
        "approved": accepted,
        "declined": Q(status=S.DECLINED),
        "withdrawn": Q(status=S.WITHDRAWN),
    }[tab]


def only_committee(staff, user, tournament) -> bool:
    """Whether the reader of the applications is on a league committee and nothing more."""
    return Cap.TOURNAMENT_VOLUNTEERS_MANAGE not in staff.caps() and not on_loc(user, tournament)


def is_international(tournament) -> bool:
    return tournament.approval_mode == ApprovalMode.INTERNATIONAL


NOT_GIVEN = "none"
REGION_CHOICES = {
    **dict(home_region_choices(region_choices(), not_listed=NOT_LISTED)),
    NOT_GIVEN: "Not given",
}
AGE_GROUPS = {
    "under-18": "Under 18",
    "18-29": "18 to 29",
    "30-49": "30 to 49",
    "50-up": "50 and over",
    NOT_GIVEN: "Not given",
}


def age_group(age) -> str:
    if age is None:
        return NOT_GIVEN
    if age < 18:
        return "under-18"
    return "18-29" if age < 30 else "30-49" if age < 50 else "50-up"


class ApplicationReaderMixin(RoleRequiredMixin):
    """The pages of Volunteer applications: whoever decides applications (organizers and league
    committees) and the LOC."""

    required_role = "the organizers, the league committees and the LOC"
    tab = "waiting"

    def has_required_role(self, user, tournament) -> bool:
        if only_committee(self.staff, user, tournament) and self.tab not in COMMITTEE_TABS:
            return False
        return Cap.STAFF_GRANT in self.staff.caps() or on_loc(user, tournament)

    def get(self, request, *args, **kwargs):
        # Behind the role check: who may not read the applications is refused, not forwarded.
        if self.tab in missing_tabs(self.tournament):
            return redirect("tournament:applications", slug=self.tournament.slug)
        return super().get(request, *args, **kwargs)


class ApplicationListView(ApplicationReaderMixin, SlotManagerNoticeMixin, TemplateView):
    """One tab of Volunteer applications (``tab``): the applications of its status that the
    caller may read, the same rule as the sidebar badge. Accepted lists only people who
    applied, never those an organizer added. The filter bar (name, wished sport, wished role,
    day, journey, region, age group) is one saved filter for all the list tabs."""

    template_name = "people/applications.html"

    @cached_property
    def days(self) -> dict[str, str]:
        """``{ISO date: label}`` of the days volunteers can help."""
        return {day.isoformat(): day_label(day) for day in availability_days(self.tournament)}

    @cached_property
    def only_committee(self) -> bool:
        return only_committee(self.staff, self.request.user, self.tournament)

    @cached_property
    def role_groups(self) -> list[tuple[str, list[str]]]:
        """The role names a wish can carry, grouped like the other role lists (general, then
        each sport; a name once): the tournament's roles, "Volunteer", and "Referee" with
        Soccer's. A referee role is wished as "Referee" (``REFEREE_WISH``), never by its own
        name."""
        by_sport: dict[str, list[str]] = {"": [], **{sport.value: [] for sport in SPORTS_ORDERED}}
        roles = self.tournament.roles.filter(is_referee=False).order_by("name")
        for name, sport in roles.values_list("name", "sport"):
            by_sport.setdefault(sport, []).append(name)
        by_sport[""].append(VOLUNTEER_WISH)
        by_sport[Sport.SOCCER].append(REFEREE_WISH)
        seen: set[str] = set()
        groups = []
        for sport, names in by_sport.items():
            names = [name for name in dict.fromkeys(names) if name not in seen]
            seen.update(names)
            if names:
                label = Sport(sport).label if sport else GENERAL_GROUP_LABEL
                groups.append((label, names))
        return groups

    @cached_property
    def role_names(self) -> list[str]:
        return [name for _, names in self.role_groups for name in names]

    @cached_property
    def sees_referee_answers(self) -> bool:
        """The card on the application says only organizers and the Soccer committee read the
        answers (``may_see_answers``)."""
        return may_see_answers(self.staff)

    @cached_property
    def filter_spec(self) -> FilterSpec:
        return FilterSpec(
            key=APPLICATIONS_LIST,
            fields={
                "q": clean_text,
                "sport": multi_cleaner(set(League.Type.values)),
                "role": multi_cleaner(set(self.role_names)),
                "day": multi_cleaner(set(self.days)),
                "travel": multi_cleaner(set(TRAVEL_CHOICES)),
                "region": multi_cleaner(set(REGION_CHOICES)),
                "age": multi_cleaner(set(AGE_GROUPS)),
            },
            multi=frozenset({"sport", "role", "day", "travel", "region", "age"}),
        )

    def _people(self, tab):
        return self.tournament.people.filter(tab_people(tab, committee=self.only_committee))

    def _rows(self) -> list[Person]:
        people = self._people(self.tab)
        # The waiting list starts with whoever has been on it the longest.
        since = "decided_at" if self.tab == "waitlist" else "applied_at"
        rows = decidable_applications(
            self.request.user, self.tournament, self.staff, people.order_by(since, "id")
        )
        if self.tab == "approved":
            rows.sort(key=lambda person: not person.updated)  # updated applications first
        whole = whole_day_hours(self.tournament)
        for person in rows:
            person.day_picks = day_picks(person, whole=whole)
        return rows

    @staticmethod
    def _matches(person, values) -> bool:
        """Name or e-mail contains ``q``; each picked list matches when any of its values does."""
        wishes = person.preferred_roles or []
        if "q" in values:
            query = values["q"].casefold()
            if query not in f"{person.full_name} {person.email}".casefold():
                return False
        if "sport" in values and not set(values["sport"]) & set(person.wished_sports()):
            return False
        if "role" in values:
            names = {name.casefold() for name in values["role"]}
            if not any(wish["role_name"].casefold() in names for wish in wishes):
                return False
        if "travel" in values and not any(getattr(person, name) for name in values["travel"]):
            return False
        if "region" in values and (person.region or NOT_GIVEN) not in values["region"]:
            return False
        if "age" in values and age_group(person.age) not in values["age"]:
            return False
        return "day" not in values or bool(
            set(values["day"]) & {day.isoformat() for day in person.day_picks}
        )

    def _offer_sports(self):
        """The sports whose review numbers the caller sees on the rows: every one for
        organizers (None), else their committees' (Ruling AW)."""
        if Cap.TOURNAMENT_SETTINGS in self.staff.caps():
            return None
        return {s.value for s in Sport if Cap.VOLUNTEERS_MANAGE in self.staff.caps(None, s)}

    def _updated_count(self, rows) -> int:
        """Approved people the caller may decide whose application is updated: new wishes, a
        note not yet read, or (for those who read the answers) a referee's answers with an open
        row. On the Approved tab ``rows`` are those people; elsewhere they are looked up."""
        if self.tab != "approved":
            rows = decidable_applications(
                self.request.user,
                self.tournament,
                self.staff,
                self._people("approved").order_by("id"),
            )
        return sum(person.updated for person in rows)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        rows = self._rows()
        state = resolve_filters(self.request, self.tournament, self.filter_spec)
        people = [person for person in rows if self._matches(person, state.values)]
        offers = offer_labels(people, self._offer_sports())
        # A person with a referee record has their answers on the person's page, with what
        # changed; the row keeps the full answers only for someone who has no record yet.
        with_record = set(
            Referee.objects.filter(person__in=people).values_list("person_id", flat=True)
        )
        waiting_people = [person for person in people if person.pk not in with_record]
        answer_lookup = (
            answer_names(waiting_people) if self.sees_referee_answers and waiting_people else None
        )
        for person in people:
            person.change_line = change_line(person, referee_reader=self.sees_referee_answers)
            person.review_offers_shown = offers.get(person.pk, [])
            person.preferred_leagues = preferred_leagues(person)
            person.availability_lines = availability_lines(person.day_picks)
            person.referee_card = (
                describe(person, answer_lookup)
                if answer_lookup and person.pk not in with_record
                else []
            )
        # Earlier applications the organizers deleted, matched on the e-mail: theirs alone.
        organizer = Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps()
        emails = {person.pk: application_email(person) for person in people} if organizer else {}
        markers = markers_by_email(self.tournament, emails.values()) if organizer else {}
        mark_rows(self, people, self.tab)
        for person in people:
            person.application_markers = markers.get(emails.get(person.pk), [])
        sport_choices = dict(League.Type.ordered_choices())
        role_choices = {name: name for name in self.role_names}
        ctx.update(
            filter_bar_context(
                self.filter_spec,
                state,
                shown=len(people),
                total=len(rows),
                noun="application",
                q_label="Name or email",
                choices=(
                    ("sport", "League", sport_choices),
                    ("role", "Role", role_choices),
                    ("day", "Day", self.days),
                    ("travel", "Journey", TRAVEL_CHOICES),
                    ("region", "Region", REGION_CHOICES),
                    ("age", "Age", AGE_GROUPS),
                ),
            )
        )
        changed = self._updated_count(rows)
        # One group per league of the first wish; the sport filter folds the others. The waiting
        # list is one table, or its order would hold only inside each group.
        groups = (
            [] if self.tab == "waitlist" else wish_groups(people, state.values.get("sport") or ())
        )
        shown = [person for group in groups for person in group.people] or people
        for before, person, after in zip([None, *shown], shown, [*shown[1:], None], strict=False):
            person.previous_shown, person.next_shown = before, after
        ctx.update(
            tab=self.tab,
            tabs=application_tabs(self, self.tab, updated=changed),
            changed_count=changed,
            is_organizer=organizer,
            international=is_international(self.tournament),
            committees_accept=committees_accept(self.tournament),
            **self._several(people),
            sees_diet=organizer or on_loc(self.request.user, self.tournament),
            manages_volunteers=organizer,
            opens_groups=GroupRights(self.request.user, self.tournament, self.staff).opens,
            question_count=sum(person.open_enquiry is not None for person in people),
            retract_count=sum(person.retraction_requested_at is not None for person in people),
            # The link to the viewer's volunteer items on the dashboard (``?todo=volunteers``, for
            # that visit alone).
            todo_count=open_count(self.tournament, self.staff, self.request.user),
            people=people,
            groups=groups,
            sport_choices=list(sport_choices.items()),
            role_choices=[(label, [(n, n) for n in names]) for label, names in self.role_groups],
            day_choices=list(self.days.items()),
            travel_choices=list(TRAVEL_CHOICES.items()),
            region_choices=list(REGION_CHOICES.items()),
            age_choices=list(AGE_GROUPS.items()),
        )
        return ctx

    def _several(self, people) -> dict:
        """What the bar under the lists does with several ticked applications (``bulk``: the
        decision; empty: no bar) and, on Acceptance emails, the ``sample`` of the email."""
        # Whether the reader accepts here, or sends the application on to a committee.
        accepts = self.only_committee or not committees_accept(self.tournament)
        steps = {
            "waiting": ("can_choose", "can_approve") if accepts else ("can_league",),
            "committee": ("can_choose",) if self.only_committee else ("can_league",),
            "emails": ("can_send",),
            "waitlist": ("can_unlist",),
        }.get(self.tab, ())
        for person in people:
            person.tickable = any(getattr(person, step) for step in steps)
        ticked = next((person for person in people if person.tickable), None)
        if ticked is None:
            return {"bulk": ""}
        if self.tab == "waitlist":
            return {"bulk": "unlist"}
        bulk = "league"
        if self.tab == "emails":
            bulk = "approve"
        elif accepts:
            bulk = "choose" if is_international(self.tournament) else "approve"
        if self.tab != "emails":
            return {"bulk": bulk, "bulk_leagues": ticked.league_picks}
        [mail, *_own] = acceptance_mails(
            ticked,
            (),
            group=group_label(ticked),
            next_step=partial(after_acceptance, ticked),
        )
        return {"bulk": bulk, "sample": ticked, "sample_mail": mail}


def application_tabs(view, active, *, updated=0) -> list[dict]:
    """The Volunteer applications tab bar: a league committee sees Waiting and Accepted, the LOC
    every list, and organizers also Drafts, Form and Settings. Every list carries how many it
    has, and Accepted also how many of them are ``updated`` ("Accepted (5, 2 updated)")."""
    tournament = view.tournament
    count = partial(decidable_count, view.request.user, tournament.slug, view.staff)
    committee = only_committee(view.staff, view.request.user, tournament)
    lists = partial(tab_people, committee=committee)
    caps = view.staff.caps()
    hidden = missing_tabs(tournament)
    if committee:
        hidden |= {key for key, *_ in APPLICATION_TABS if key not in COMMITTEE_TABS}
    if Cap.TOURNAMENT_VOLUNTEERS_MANAGE not in caps:
        hidden |= {"drafts", "settings"}
    if Cap.TOURNAMENT_SETTINGS not in caps:
        hidden.add("form")
    counts = {
        key: count(where=lists(key))
        for key, *_ in APPLICATION_TABS
        if key not in hidden | {"drafts", "form", "settings"}
    }
    if "drafts" not in hidden:
        counts["drafts"] = unsent_drafts(tournament).count()
    spec = [tab for tab in APPLICATION_TABS if tab[0] not in hidden]
    tabs = tab_items(view.request, spec, active, slug=tournament.slug)
    for item in tabs:
        if item["key"] == "waiting" and not committee:
            item["label"] = "To vet"
        notes = [str(counts[item["key"]])] if counts.get(item["key"]) else []
        if item["key"] == "approved" and updated:
            notes.append(f"{updated} updated")
        if notes:
            item["label"] = f"{item['label']} ({', '.join(notes)})"
    return tabs


class ApplicationCommentView(_ApplicationDeciderMixin, View):
    """POST ``body`` to write a note on one application the caller reads
    (``core.people.comments``)."""

    http_method_names = ["post"]
    MAX_LENGTH = 2000

    def has_required_role(self, user, tournament) -> bool:
        return self.viewer.reads

    def post(self, request, *args, **kwargs):
        body = (request.POST.get("body") or "").strip()
        if not 0 < len(body) <= self.MAX_LENGTH:
            messages.error(request, "A note needs 1 to 2000 characters.")
            return self._back()
        try:
            with transaction.atomic():
                tournament = lock_tournament(self.tournament.pk)
                # The application and the caller's rights as they are now: the check before
                # the lock read their groups and roles as they were then.
                person = tournament.people.filter(pk=self.target.pk).first()
                if person is None:
                    raise PermissionDenied(
                        f"The application from {self.target.full_name} was deleted."
                    )
                add_comment(person, request.user, staff_snapshot(request.user, tournament), body)
        except PermissionDenied as exc:
            messages.error(request, str(exc))
        return self._back()


class ApplicationRejectionView(_ApplicationDeciderMixin, TemplateView):
    """The "Not accepted" e-mail of one application (``core.mail.volunteer_texts``). GET
    shows its text for editing. POST ``action=send`` sends the approver's ``subject`` and
    ``body``; ``action=skip`` keeps it as a to-do, with the ``skip_note`` why and, in
    ``skip_asked``, another approver asked to look. Both post the ``notice`` the editor showed:
    once another one waits (the application was reopened and not accepted again), nothing is
    done. Nothing reaches the applicant until an approver sends it, and a notice whose mail did
    not go out stays open."""

    template_name = "people/application_rejection.html"

    def has_required_role(self, user, tournament) -> bool:
        return self.viewer.organizer

    def permission_denied_message(self) -> str:
        return "Only the organizers send the email to someone who is not accepted."

    http_method_names = ["get", "post"]

    def _notice(self):
        return open_rejection_notices(self.tournament).filter(person=self.target).first()

    def _handlers(self) -> list:
        """Whom a skip may ask to look: the others who may act on this notice."""
        mine = self.request.user.pk
        return [user for user in notice_handlers(self.tournament, self.target) if user.pk != mine]

    def _editor(self, notice, typed=None, *, note: str, asked: str):
        """``typed``: the posted text, to keep; default: the saved text for this reader."""
        language, *text = editable_text(self.target, Purpose.REJECTED)
        subject, body = typed or text
        return self.render_to_response(
            self.get_context_data(
                person=self.target,
                notice=notice,
                to=address(self.target),
                language=language,
                language_name=dict(settings.LANGUAGES)[language]
                if other_languages(self.tournament)
                else "",
                subject=subject,
                body=body,
                note=note,
                asked=asked,
                handlers=[(str(u.pk), u.get_full_name() or u.email) for u in self._handlers()],
                back=safe_next_url(self.request) or self._home("applications_declined"),
            )
        )

    def get(self, request, *args, **kwargs):
        notice = self._notice()
        if notice is None:
            messages.info(request, "No email waits for this applicant.")
            return self._back()
        asked = str(notice.skip_asked_id or "")
        return self._editor(notice, note=notice.skip_note, asked=asked)

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        typed = request.POST.get("subject", ""), request.POST.get("body", "")
        note = (request.POST.get("skip_note") or "").strip()[:500]
        picked = request.POST.get("skip_asked") or ""
        asked = None
        if action == "skip" and picked:
            asked = next((u for u in self._handlers() if str(u.pk) == picked), None)
            if asked is None:
                messages.error(request, "Choose someone who handles this email.")
                return self._editor(self._notice(), typed, note=note, asked="")
        skipped = False
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk)
            decision = self._notice()
            if decision is not None:
                staff = staff_snapshot(request.user, tournament)
                if not viewer_rights(request.user, tournament, staff, decision.person).organizer:
                    messages.error(request, rights_changed_message(decision.person))
                    return self._back()
            shown = decision is not None and str(decision.pk) == request.POST.get("notice")
            if shown and action == "skip":
                skipped = skip_rejection_notice(decision, by=request.user, note=note, asked=asked)
        if decision is None:
            messages.error(request, "No email waits for this applicant.")
        elif not shown:
            messages.error(
                request,
                f"The email for {self.target.full_name} changed while your page was "
                "open, so nothing was done. Look at it again.",
            )
        elif action == "skip":
            if skipped:
                messages.success(request, "Skipped the email.")
        elif action == "send":
            # Sent once the tournament lock is let go, so a slow mail server holds up only a
            # lift of this veto or an archive, which wait for the notice's row lock. It lets
            # only one of two approvers send it.
            if not self._send(request, decision):  # keep what was typed
                return self._editor(decision, typed, note=note, asked=picked)
        else:
            messages.error(request, "Choose send or skip.")
        return self._back()

    def _send(self, request, decision) -> bool:
        """Whether the notice is settled. False leaves the editor open: a text is missing, or
        the mail did not go out and the notice stays open."""
        subject = " ".join((request.POST.get("subject") or "").split())
        body = (request.POST.get("body") or "").strip()
        if not subject or not body:
            messages.error(request, "An email needs a subject and a body.")
            return False
        try:
            if send_rejection_notice(decision, subject, body, by=request.user):
                messages.success(request, "Sent the email.")
            else:
                messages.warning(
                    request,
                    f"The email for {self.target.full_name} was not sent: it went "
                    "out already, or the application was reopened, or the tournament was archived.",
                )
        except NoticeNotSent:
            messages.error(
                request,
                "The email could not be sent. It stays open: try again, or skip it for now.",
            )
            return False
        return True
