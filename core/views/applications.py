"""The Volunteer applications page (People): the tabs Waiting, Held, Accepted and Declined over
the applications the caller may decide (``core.people.applications``), and Drafts for those who
manage volunteers (:func:`application_tabs`), each its own URL. What a row's buttons post is
``core.views.application_actions``.

An approved person whose application was updated is marked on the Accepted tab and settled on the
person's page (``core.views.person_page``): this page decides only new applications.
"""

from functools import cached_property

from django.db.models import Q
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.calendar.hours import availability_days, day_label
from core.forms.applications import ApplicationRulesForm, ResponseTimesForm
from core.forms.join import JoinSettingsForm
from core.mixins import CapabilityRequiredMixin
from core.models import League
from core.people.applications import decidable_applications, decidable_count
from core.people.approval_models import ApprovalMode
from core.people.approvers import Approver
from core.people.availability import availability_lines, day_picks, whole_day_hours
from core.people.consent import current_notice, edit_token, own_text
from core.people.drafts import unsent_drafts
from core.people.models import REFEREE_WISH, VOLUNTEER_WISH, Person
from core.people.notice_mail import notice_mail_recipients
from core.people.referee_answers import answer_names, describe, may_see_answers
from core.people.retract import application_email, markers_by_email
from core.people.role_tokens import GENERAL_GROUP_LABEL
from core.people.slot_manager import SlotManagerNoticeMixin
from core.people.todo import open_count
from core.people.wishes import shown_wishes, wish_groups
from core.roles import Cap, Sport
from core.views.application_panels import mark_rows
from core.views.application_settings import group_purposes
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

#: The saved-filter key of the page (``core.web.saved_filters``): one filter for all its list
#: tabs, so the tab, never a saved filter, chooses the status.
APPLICATIONS_LIST = "applications"

#: The tab bar: (key, label, view name), in tab order (:func:`application_tabs`).
APPLICATION_TABS = (
    ("drafts", "Drafts", "tournament:applications_drafts"),
    ("waiting", "Waiting", "tournament:applications"),
    ("held", "Held", "tournament:applications_held"),
    ("approved", "Accepted", "tournament:applications_approved"),
    ("declined", "Declined", "tournament:applications_declined"),
    ("settings", "Settings", "tournament:applications_settings"),
)

TAB_STATUS = {
    "waiting": (Person.Status.APPLIED,),
    "held": (Person.Status.HELD,),
    "approved": (Person.Status.APPROVED,),
    "declined": (Person.Status.DECLINED,),
}

HELD = Q(status=Person.Status.HELD)
#: Who of the Accepted lists: people who applied, and people an organizer added who sent a
#: change since.
ACCEPTED_LISTED = (
    Q(applied_at__isnull=False) | Q(wishes_changed_at__isnull=False) | ~Q(application_decided={})
)


class ApplicationListView(CapabilityRequiredMixin, SlotManagerNoticeMixin, TemplateView):
    """One tab of Volunteer applications (``tab``): the applications of its status that the
    caller may decide, the same rule as the sidebar badge. Accepted lists only people who
    applied, never those an organizer added. The filter bar (name, wished sport, wished role,
    day) is one saved filter for all the list tabs."""

    template_name = "people/applications.html"
    required_caps = Cap.STAFF_GRANT
    tab = "waiting"

    @cached_property
    def approver(self) -> Approver:
        return Approver(self.request.user, self.tournament, self.staff)

    @cached_property
    def days(self) -> dict[str, str]:
        """``{ISO date: label}`` of the days volunteers can help."""
        return {day.isoformat(): day_label(day) for day in availability_days(self.tournament)}

    @cached_property
    def role_groups(self) -> list[tuple[str, list[str]]]:
        """The role names a wish can carry, grouped like the other role lists (general, then
        each sport; a name once): the tournament's roles, "Volunteer", and "Referee" with
        Soccer's. A referee role is wished as "Referee" (``REFEREE_WISH``), never by its own
        name."""
        by_sport: dict[str, list[str]] = {"": [], **{sport.value: [] for sport in Sport.ordered()}}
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
            },
            multi=frozenset({"sport", "role", "day"}),
        )

    def _people(self, tab):
        people = self.tournament.people.filter(status__in=TAB_STATUS[tab])
        if tab == "approved":
            people = people.filter(ACCEPTED_LISTED)
        return people

    def _rows(self) -> list[Person]:
        people = self._people(self.tab)
        rows = decidable_applications(self.approver, people.order_by("applied_at", "id"))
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
        return "day" not in values or bool(
            set(values["day"]) & {day.isoformat() for day in person.day_picks}
        )

    def _offer_sports(self):
        """The sports whose review numbers the caller sees on the rows: every one for
        organizers (None), else their committees' and the sports they decide as a fellow
        volunteer."""
        if self.approver.organizer:
            return None
        return self.staff.managed_sports | self.approver.peer_sports

    def get(self, request, *args, **kwargs):
        # Held is a tab only while it shows (``application_tabs``): its URL lands on Waiting
        # in regular mode with nobody held, e.g. from a bookmark kept after a mode switch.
        if self.tab == "held" and not shows_held(
            self.approver, decidable_count(self.approver, HELD)
        ):
            return redirect("tournament:applications", slug=self.tournament.slug)
        return super().get(request, *args, **kwargs)

    def _updated_count(self, rows) -> int:
        """Approved people the caller may decide whose application is updated: new wishes, a
        note not yet read, or (for those who read the answers) a referee's answers with an open
        row. On the Approved tab ``rows`` are those people; elsewhere they are looked up."""
        if self.tab != "approved":
            rows = decidable_applications(self.approver, self._people("approved").order_by("id"))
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
            person.review_offers_shown = offers.get(person.pk, [])
            person.ranked_wishes = shown_wishes(person)
            person.availability_lines = availability_lines(person.day_picks)
            person.referee_card = (
                describe(person, answer_lookup)
                if answer_lookup and person.pk not in with_record
                else []
            )
            if person.updated and person.join_link_id:
                person.requested_roles = [role.label for role in person.join_link.roles.all()]
        # Earlier applications the organizers deleted, matched on the e-mail: theirs alone.
        organizer = Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps()
        emails = {person.pk: application_email(person) for person in people} if organizer else {}
        markers = markers_by_email(self.tournament, emails.values()) if organizer else {}
        # Comments, the rejection notice and the steps of a hold are the approvers'.
        mark_rows(self.approver, people, self.tab)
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
                q_label="Name or e-mail",
                choices=(
                    ("sport", "Sport", sport_choices),
                    ("role", "Role", role_choices),
                    ("day", "Day", self.days),
                ),
            )
        )
        changed = self._updated_count(rows)
        ctx.update(
            tab=self.tab,
            tabs=application_tabs(self, self.tab, updated=changed),
            changed_count=changed,
            is_organizer=organizer,
            international=self.tournament.approval_mode == ApprovalMode.INTERNATIONAL,
            manages_volunteers=self.holds(Cap.VOLUNTEERS_MANAGE),
            retract_count=sum(person.retraction_requested_at is not None for person in people),
            # The link to the viewer's volunteer items on the dashboard (``?todo=volunteers``, for
            # that visit alone).
            todo_count=open_count(self.tournament, self.staff, self.request.user),
            people=people,
            # One group per league of the first wish; the sport filter folds the others.
            groups=wish_groups(people, state.values.get("sport") or ()),
            sport_choices=list(sport_choices.items()),
            role_choices=[(label, [(n, n) for n in names]) for label, names in self.role_groups],
            day_choices=list(self.days.items()),
        )
        return ctx


def application_tabs(view, active, *, updated=0) -> list[dict]:
    """The Volunteer applications tab bar. Drafts shows to those who manage volunteers, Held
    while the tournament decides in international mode or someone is held, Settings to
    organizers. Every tab but Settings carries how many it lists, and Accepted also how many of
    them are ``updated`` ("Accepted (5, 2 updated)")."""
    tournament = view.tournament
    approver = Approver(view.request.user, tournament, view.staff)
    counts = {
        "waiting": decidable_count(approver, Q(status=Person.Status.APPLIED)),
        "held": decidable_count(approver, HELD),
        "approved": decidable_count(approver, Q(status=Person.Status.APPROVED) & ACCEPTED_LISTED),
        "declined": decidable_count(approver, Q(status=Person.Status.DECLINED)),
    }
    hidden = set()
    if view.holds(Cap.VOLUNTEERS_MANAGE):
        counts["drafts"] = unsent_drafts(tournament).count()
    else:
        hidden.add("drafts")
    if not view.holds(Cap.TOURNAMENT_VOLUNTEERS_MANAGE):
        hidden.add("settings")
    if not shows_held(approver, counts["held"]):
        hidden.add("held")
    spec = [tab for tab in APPLICATION_TABS if tab[0] not in hidden]
    tabs = tab_items(view.request, spec, active, slug=tournament.slug)
    for item in tabs:
        notes = [str(counts[item["key"]])] if counts.get(item["key"]) else []
        if item["key"] == "approved" and updated:
            notes.append(f"{updated} updated")
        if notes:
            item["label"] = f"{item['label']} ({', '.join(notes)})"
    return tabs


def shows_held(approver, held: int) -> bool:
    """Whether the Held tab shows: in international mode, or while ``held``, how many held
    applications the caller may decide, is not zero."""
    return approver.tournament.approval_mode == ApprovalMode.INTERNATIONAL or bool(held)


class ApplicationSettingsView(CapabilityRequiredMixin, TemplateView):
    """The Settings tab of Volunteer applications (organizers): who may decide applications
    (saved by ``core.views.staff.JoinSettingsView``), the tournament's own privacy notice and
    the past tournaments a volunteer can tick."""

    template_name = "people/applications_settings.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        organizer = self.holds(Cap.TOURNAMENT_SETTINGS)
        return super().get_context_data(
            decision_switch=JoinSettingsForm(
                instance=self.tournament, fields=["volunteers_may_decide_requests"]
            ),
            tabs=application_tabs(self, "settings"),
            volunteer_events=self.tournament.volunteer_events.all(),
            is_organizer=organizer,
            rules_form=ApplicationRulesForm(instance=self.tournament) if organizer else None,
            times_form=ResponseTimesForm(instance=self.tournament) if organizer else None,
            notice_own=own_text(self.tournament) if organizer else "",
            notice_token=edit_token(self.tournament) if organizer else "",
            notice_shown=current_notice(self.tournament) if organizer else None,
            notice_mail_count=len(notice_mail_recipients(self.tournament)) if organizer else 0,
            approval_groups=self.tournament.approval_groups.prefetch_related("members__user"),
            draft_count=unsent_drafts(self.tournament).count(),
            group_purposes=group_purposes(),
            **kwargs,
        )
