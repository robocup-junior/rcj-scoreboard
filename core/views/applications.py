"""The Volunteer applications page (People): the tabs Waiting, Held, Accepted and Declined over
the applications the caller may decide (``core.people.applications``), and Drafts for those who
manage volunteers (:func:`application_tabs`), each its own URL, and the decision with its role
picker.

Approving gives the picked roles in the same step: the picker starts with the first wish's role
(and the join link's roles, or the tournament's default roles); the server gives only roles the
picker offered. An approved person whose application was updated (Ruling G) is marked on the
Accepted tab and settled on the person's page (``core.views.person_page``): this page decides
only new applications.
"""

from functools import cached_property, partial
from urllib.parse import urlencode

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.archive import TournamentArchived, lock_tournament
from core.calendar.hours import availability_days, day_label
from core.forms.application_rules import ApplicationRulesForm
from core.forms.join import JoinSettingsForm
from core.forms.notice import NoticeForm
from core.forms.response_times import ResponseTimesForm
from core.i18n.content import other_languages
from core.mail.volunteer_texts import (
    Purpose,
    acceptance_mails,
    address,
    rejection_text,
    send_now,
    volunteer_mail,
)
from core.mixins import CapabilityRequiredMixin, RoleRequiredMixin, archived_response
from core.models import League
from core.people.accommodation import night_words, set_block
from core.people.accommodation_models import AccommodationRequest
from core.people.applications import (
    GROUP,
    HOST_OR_COMMITTEE,
    PEER,
    confirm_offer,
    decidable_applications,
    decidable_count,
    decider_kind,
    decision_defaults,
    offered_roles,
    peer_sports,
    picked_roles,
    prefilled_roles,
    shown_wishes,
)
from core.people.approval import (
    A,
    Move,
    Refused,
    changed_message,
    decide,
    hold_roles,
    hold_steps,
    offer_changed_message,
    plan,
    rights_changed_message,
    seen_state,
    step_name,
)
from core.people.approval_models import ApprovalMode, PersonComment
from core.people.approvers import approver_move, notice_handlers, notify_hold
from core.people.availability import availability_lines, day_picks, whole_day_hours
from core.people.comments import add_comment
from core.people.consent import current_notice
from core.people.drafts import unsent_drafts
from core.people.models import REFEREE_WISH, VOLUNTEER_WISH, Person
from core.people.nav import APPLICATION_TABS, APPLICATIONS_LIST
from core.people.notice_mail import notice_mail_recipients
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
from core.people.wish_groups import wish_groups
from core.regions import region_choices
from core.roles import SPORTS_ORDERED, Cap, Sport
from core.scopes import staff_snapshot
from core.views.application_panels import mark_rows
from core.views.application_settings import group_purposes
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

#: The decision a form posts, and the action it asks for. The three approvals are one action:
#: which step it takes follows from the application and the decider, and the view refuses one
#: whose button named another step (``core.people.approval.step_name``).
DECISIONS = {
    "approve": A.APPROVE,
    "hold": A.APPROVE,
    "confirm": A.APPROVE,
    "decline": A.VETO,
    "lift": A.LIFT_VETO,
    "waitlist": A.WAITLIST,
    "unlist": A.UNLIST,
}

TAB_STATUS = {
    "waiting": (Person.Status.APPLIED,),
    "held": (Person.Status.HELD,),
    "waitlist": (Person.Status.WAITLISTED,),
    "approved": (Person.Status.APPROVED,),
    "declined": (Person.Status.DECLINED,),
}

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


NOT_GIVEN = "none"
REGION_CHOICES = {**dict(region_choices()), NOT_GIVEN: "Not given"}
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


class ApplicationListView(CapabilityRequiredMixin, SlotManagerNoticeMixin, TemplateView):
    """One tab of Volunteer applications (``tab``): the applications of its status that the
    caller may decide, the same rule as the sidebar badge. Accepted lists only people who
    applied, never those an organizer added. The filter bar (name, wished sport, wished role,
    day, journey, region, age group) is one saved filter for all the list tabs."""

    template_name = "people/applications.html"
    required_caps = Cap.STAFF_GRANT
    tab = "waiting"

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
        people = self.tournament.people.filter(status__in=TAB_STATUS[tab])
        if tab == "approved":
            people = people.filter(ACCEPTED_LISTED)
        return people

    def _rows(self) -> list[Person]:
        people = self._people(self.tab)
        # Organizers, committees and volunteers of the application's sport (Ruling AW).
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
        organizers (None), else their committees' and the sports they decide as a fellow
        volunteer (Ruling AW)."""
        if Cap.TOURNAMENT_SETTINGS in self.staff.caps():
            return None
        committees = {s.value for s in Sport if Cap.VOLUNTEERS_MANAGE in self.staff.caps(None, s)}
        return committees | peer_sports(self.request.user, self.tournament)

    def get(self, request, *args, **kwargs):
        # Held is a tab only while it shows (``application_tabs``): its URL lands on Waiting
        # in regular mode with nobody held, e.g. from a bookmark kept after a mode switch.
        if self.tab == "held" and not shows_held(self, held_count(self)):
            return redirect("tournament:applications", slug=self.tournament.slug)
        return super().get(request, *args, **kwargs)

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
        beds = dict(
            AccommodationRequest.objects.filter(person__in=people).values_list(
                "person_id", "nights"
            )
        )
        for person in people:
            person.bed_nights = night_words(beds.get(person.pk) or [], long=True)
            person.change_line = change_line(person, referee_reader=self.sees_referee_answers)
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
                q_label="Name or e-mail",
                choices=(
                    ("sport", "Sport", sport_choices),
                    ("role", "Role", role_choices),
                    ("day", "Day", self.days),
                    ("travel", "Journey", TRAVEL_CHOICES),
                    ("region", "Region", REGION_CHOICES),
                    ("age", "Age", AGE_GROUPS),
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
            travel_choices=list(TRAVEL_CHOICES.items()),
            region_choices=list(REGION_CHOICES.items()),
            age_choices=list(AGE_GROUPS.items()),
        )
        return ctx


def application_tabs(view, active, *, updated=0) -> list[dict]:
    """The Volunteer applications tab bar. Drafts shows to those who manage volunteers, Held
    while the tournament decides in international mode or someone is held, Settings to
    organizers. Every tab but Settings carries how many it lists, and Accepted also how many of
    them are ``updated`` ("Accepted (5, 2 updated)")."""
    tournament = view.tournament
    count = partial(decidable_count, view.request.user, tournament.slug, view.staff)
    counts = {
        "waiting": count(where=Q(status=Person.Status.APPLIED)),
        "held": held_count(view),
        "waitlist": count(where=Q(status=Person.Status.WAITLISTED)),
        "approved": count(where=Q(status=Person.Status.APPROVED) & ACCEPTED_LISTED),
        "declined": count(where=Q(status=Person.Status.DECLINED)),
    }
    hidden = set()
    if view.holds(Cap.VOLUNTEERS_MANAGE):
        counts["drafts"] = unsent_drafts(tournament).count()
    else:
        hidden.add("drafts")
    if not view.holds(Cap.TOURNAMENT_VOLUNTEERS_MANAGE):
        hidden.add("settings")
    if not shows_held(view, counts["held"]):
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


def held_count(view) -> int:
    """How many held applications the caller may decide."""
    return decidable_count(
        view.request.user, view.tournament.slug, view.staff, where=Q(status=Person.Status.HELD)
    )


def shows_held(view, held: int) -> bool:
    """Whether the Held tab shows: in international mode, or while ``held`` (the caller's
    :func:`held_count`) is not zero."""
    return view.tournament.approval_mode == ApprovalMode.INTERNATIONAL or bool(held)


class ApplicationSettingsView(CapabilityRequiredMixin, TemplateView):
    """The Settings tab of Volunteer applications (organizers): who may decide applications
    (saved by ``core.views.staff.JoinSettingsView``) and the tournament's own privacy notice."""

    template_name = "people/applications_settings.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        organizer = self.holds(Cap.TOURNAMENT_SETTINGS)
        return super().get_context_data(
            decision_switch=JoinSettingsForm(
                instance=self.tournament, fields=["volunteers_may_decide_requests"]
            ),
            tabs=application_tabs(self, "settings"),
            is_organizer=organizer,
            rules_form=ApplicationRulesForm(instance=self.tournament) if organizer else None,
            times_form=ResponseTimesForm(instance=self.tournament) if organizer else None,
            notice_form=NoticeForm(tournament=self.tournament) if organizer else None,
            notice_shown=current_notice(self.tournament) if organizer else None,
            notice_mail_count=len(notice_mail_recipients(self.tournament)) if organizer else 0,
            approval_groups=self.tournament.approval_groups.prefetch_related("members__user"),
            draft_count=unsent_drafts(self.tournament).count(),
            group_purposes=group_purposes(),
            **kwargs,
        )


class _ApplicationDeciderMixin(RoleRequiredMixin):
    """Who may decide an application: organizers, the committees of the wished leagues' sports,
    the members of an approval group and, if the tournament allows it, its volunteers holding a
    role of a wished sport (``core.people.applications.decider_kind``, Ruling AW)."""

    @cached_property
    def target(self) -> Person:
        # Scoped to the URL tournament so a foreign pk 404s.
        return get_object_or_404(self.tournament.people, pk=self.kwargs["pk"])

    @cached_property
    def decider(self) -> str | None:
        return decider_kind(self.request.user, self.tournament, self.staff, self.target)

    def has_required_role(self, user, tournament) -> bool:
        return self.decider is not None

    def permission_denied_message(self) -> str:
        return (
            "Only the tournament's organizers, the committee of the wished league's sport and "
            "(if the organizers allow it) its other volunteers can decide a volunteer application."
        )

    def _home(self, tab="applications") -> str:
        """Where to go when the posting page sent no ``next``: the applications ``tab`` for those
        who see Volunteer applications, else the dashboard (a group member or a peer)."""
        name = tab if Cap.STAFF_GRANT in self.staff.caps() else "dashboard"
        return reverse(f"tournament:{name}", kwargs={"slug": self.tournament.slug})

    def _back(self):
        """Back to the page that posted, if its ``next`` is safe; else :meth:`_home`."""
        return redirect(safe_next_url(self.request) or self._home())


class _ApplicationApproverMixin(_ApplicationDeciderMixin):
    """Only an approver of the application (``core.people.approvers``): a volunteer who decides
    as a peer approves and does nothing else."""

    def has_required_role(self, user, tournament) -> bool:
        return self.decider in (HOST_OR_COMMITTEE, GROUP)

    def permission_denied_message(self) -> str:
        return (
            "Only the approvers of a volunteer application can comment on it or handle its "
            "rejection notice."
        )


class ApplicationDecideView(_ApplicationDeciderMixin, View):
    """POST ``decision=approve|hold|confirm|decline|lift|waitlist|unlist`` and ``seen`` on one
    application the caller may decide. It also works in a tournament whose volunteers now apply
    in the slot manager: the veto of the last application here can still be lifted.

    ``decision`` names the step the button showed (``core.people.approval.step_name``), and
    ``seen`` the application the form showed (``core.people.approval.seen_state``). Under the
    tournament lock the view works out again who the caller is to this application and the
    step their decision would take now. When the application changed since (say a hold started
    while an approval dialog was open, or it was sent again with other wishes), what the caller
    may do with it changed (their approver group, their roles or the peer switch: no step or
    another one), or a ticked role is no longer offered, the decision is refused with a message
    saying which, and nothing happens: it would take a step the decider never saw.

    Where the application goes is ``core.people.approval``: in regular mode ``approve`` accepts
    a waiting applicant; in international mode ``hold`` holds it for the other side, and the
    other side's ``confirm`` accepts it. ``decline`` vetoes a waiting or held applicant and
    ``lift`` lifts a veto. ``waitlist`` puts a waiting or held applicant on the waiting list and
    mails them; ``unlist`` puts them back to Waiting and mails nothing. A peer only approves (``approve``) a waiting applicant.

    The step that accepts gives the roles in the same step: ``roles`` (role ids; ``roles_shown``
    says the picker was posted, else the picker's pre-filled roles apply), all of which the
    picker must still offer. The applicant then gets one mail: the texts of the new roles,
    or the accepted text. An approval that starts a hold picks its roles the same way and needs
    at least one: they are kept on its step and given only if the hold runs out
    (``core.people.approval.expire_holds``). A hold and a veto mail the applicant nothing.
    The confirmation is offered the roles the hold started with too, pre-ticked, even those the
    confirmer could not give (``core.people.applications.confirm_offer``); those it keeps are
    given as the first approver's.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        try:
            return self._decide(request)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)

    def _decide(self, request):
        action = DECISIONS.get(request.POST.get("decision"))
        if action is None:
            return self._back()
        try:
            with transaction.atomic():
                tournament = lock_tournament(self.tournament.pk)
                person = (
                    Person.objects.select_for_update(no_key=True).filter(pk=self.target.pk).first()
                )
                if person is None:
                    raise Refused(
                        f"The application from {self.target.full_name} was already decided."
                    )
                if request.POST.get("seen") != seen_state(person, tournament.approval_mode):
                    raise Refused(changed_message(person))
                # Who the caller is to the application now: the check before the lock read the
                # groups, the peer switch and their roles as they were then.
                staff = staff_snapshot(request.user, tournament)
                decider = decider_kind(request.user, tournament, staff, person)
                if decider is None:
                    raise Refused(rights_changed_message(person))
                move = self._plan(person, action, tournament, staff, decider)
                if step_name(move) != request.POST["decision"]:
                    raise Refused(rights_changed_message(person))
                # Read before ``decide`` accepts it: the step that started the hold.
                hold = hold_steps([person]).get(person.pk) if move.action == A.CONFIRM else None
                held = hold_roles(tournament, [hold]).get(person.pk, []) if hold else []
                outcome = decide(
                    person,
                    move,
                    actor=request.user,
                    roles=self._picked(person, tournament, decider, held)
                    if action == A.APPROVE
                    else (),
                    hold=hold,
                    sees_answers=may_see_answers(staff),
                    warns=decider != PEER,
                )
                if outcome.held:
                    notify_hold(person, outcome.decision)
                elif (
                    outcome.accepted
                    and self.decider != PEER
                    and "accommodation_block" in request.POST
                ):
                    set_block(person, request.POST["accommodation_block"])
        except Refused as exc:
            messages.info(request, str(exc))
            return self._back()
        decided = outcome.decision
        if decided.action == A.VETO:
            messages.info(request, f"Vetoed the application from {person.full_name}.")
            if decider in (HOST_OR_COMMITTEE, GROUP):
                return self._to_rejection(person)
        elif decided.action == A.LIFT_VETO:
            messages.info(request, f"Lifted the veto on the application from {person.full_name}.")
        elif decided.action == A.WAITLIST:
            if send_now(
                volunteer_mail(tournament, Purpose.WAITLISTED, reader=person, applicant=person)
            ):
                messages.success(request, f"Put {person.full_name} on the waiting list.")
            else:
                messages.warning(
                    request,
                    f"Put {person.full_name} on the waiting list, but the e-mail could not be "
                    "sent.",
                )
        elif decided.action == A.UNLIST:
            messages.success(request, f"Put {person.full_name} back to Waiting.")
        elif not outcome.accepted:
            messages.info(
                request,
                f"Approved {person.full_name} for now. A volunteer of the other side has "
                f"{tournament.approval_hold_hours} hours to confirm it; otherwise it is "
                "accepted with the roles you ticked when the hold runs out.",
            )
            for text in outcome.warnings:
                messages.warning(request, text)
        else:
            self._tell_accepted(outcome)
        return self._back()

    def _plan(self, person, action, tournament, staff, decider) -> Move:
        """The move ``action`` makes on ``person`` for the caller deciding as ``decider`` with
        ``staff``, or ``Refused``. ``tournament``: the row as locked, in the approval mode the
        form was checked against."""
        now = timezone.now()
        if decider != PEER:
            return approver_move(self.request.user, tournament, staff, person, action, now=now)
        return plan(
            person,
            A.PEER_APPROVE if action == A.APPROVE else action,
            mode=tournament.approval_mode,
            peer=True,
            now=now,
            hold_hours=tournament.approval_hold_hours,
        )

    def _picked(self, person, tournament, decider, held=()):
        """The posted roles, which the picker must still offer (else ``Refused``); without a
        posted picker, its pre-filled ones. ``held``: on a confirmation, the roles the hold
        started with, offered and pre-filled instead (``confirm_offer``)."""
        offered = offered_roles(self.request.user, tournament, decider, person)
        if held:
            offered = confirm_offer(offered, held)
        post = self.request.POST
        if post.get("roles_shown"):
            picked = picked_roles(post.getlist("roles"), offered)
            if picked is None:
                raise Refused(offer_changed_message(person))
            return picked
        if held:
            return list(held)
        defaults = decision_defaults(tournament, decider)
        return prefilled_roles(person, offered, defaults, every_wish=decider == GROUP)

    def _to_rejection(self, person):
        """On to the rejection e-mail of the veto just made, which an approver sends or skips;
        it returns to the page the veto came from."""
        url = reverse(
            "tournament:application_rejection",
            kwargs={"slug": self.tournament.slug, "pk": person.pk},
        )
        back = safe_next_url(self.request)
        return redirect(f"{url}?{urlencode({'next': back})}" if back else url)

    def _tell_accepted(self, outcome):
        """Mail the applicant one mail per text, now that the acceptance is saved, and tell the
        decider."""
        person = outcome.person
        for mail in acceptance_mails(person, outcome.newly):
            send_now(mail)
        messages.success(
            self.request,
            f"Approved {person.full_name}: now a volunteer"
            + (" and a referee." if outcome.referee else "."),
        )
        for text in outcome.warnings:
            messages.warning(self.request, text)


class ApplicationCommentView(_ApplicationApproverMixin, View):
    """POST ``body`` and ``visibility`` to comment on one application the caller approves
    (``core.people.comments``)."""

    http_method_names = ["post"]
    MAX_LENGTH = 2000

    def post(self, request, *args, **kwargs):
        body = (request.POST.get("body") or "").strip()
        visibility = request.POST.get("visibility") or PersonComment.Visibility.SHARED
        if not 0 < len(body) <= self.MAX_LENGTH or visibility not in PersonComment.Visibility:
            messages.error(request, "A comment needs 1 to 2000 characters and a valid visibility.")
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
                staff = staff_snapshot(request.user, tournament)
                add_comment(person, request.user, staff, body, visibility)
        except PermissionDenied as exc:
            messages.error(request, str(exc))
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        return self._back()


class ApplicationRejectionView(_ApplicationApproverMixin, TemplateView):
    """The rejection e-mail of one declined application (``core.mail.volunteer_texts``). GET
    shows its text for editing. POST ``action=send`` sends the approver's ``subject`` and
    ``body``; ``action=skip`` keeps it as a to-do, with the ``skip_note`` why and, in
    ``skip_asked``, another approver asked to look. Both post the ``notice`` the editor showed:
    once another one waits (the veto was lifted and the applicant vetoed again), nothing is
    done. Nothing reaches the applicant until an approver sends it, and a notice whose mail did
    not go out stays open."""

    template_name = "people/application_rejection.html"
    http_method_names = ["get", "post"]

    def _notice(self):
        return open_rejection_notices(self.tournament).filter(person=self.target).first()

    def _handlers(self) -> list:
        """Whom a skip may ask to look: the others who may act on this notice."""
        mine = self.request.user.pk
        return [user for user in notice_handlers(self.tournament, self.target) if user.pk != mine]

    def _editor(self, notice, typed=None, *, note: str, asked: str):
        """``typed``: the posted text, to keep; default: the saved text for this reader."""
        language, *text = rejection_text(self.target)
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
            messages.info(request, "No rejection notice is waiting for this applicant.")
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
                messages.error(request, "Choose someone who handles this rejection notice.")
                return self._editor(self._notice(), typed, note=note, asked="")
        skipped = False
        try:
            with transaction.atomic():
                tournament = lock_tournament(self.tournament.pk)
                decision = self._notice()
                if decision is not None:
                    staff = staff_snapshot(request.user, tournament)
                    kind = decider_kind(request.user, tournament, staff, decision.person)
                    if kind not in (HOST_OR_COMMITTEE, GROUP):
                        messages.error(request, rights_changed_message(decision.person))
                        return self._back()
                shown = decision is not None and str(decision.pk) == request.POST.get("notice")
                if shown and action == "skip":
                    skipped = skip_rejection_notice(
                        decision, by=request.user, note=note, asked=asked
                    )
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        if decision is None:
            messages.error(request, "No rejection notice is waiting for this applicant.")
        elif not shown:
            messages.error(
                request,
                f"The rejection notice for {self.target.full_name} changed while your page was "
                "open, so nothing was done. Look at it again.",
            )
        elif action == "skip":
            if skipped:
                messages.success(request, "Skipped the rejection notice.")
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
            messages.error(request, "A rejection notice needs a subject and a body.")
            return False
        try:
            if send_rejection_notice(decision, subject, body, by=request.user):
                messages.success(request, "Sent the rejection notice.")
            else:
                messages.warning(
                    request,
                    f"The rejection e-mail for {self.target.full_name} was not sent: it went "
                    "out already, or the veto was lifted, or the tournament was archived.",
                )
        except NoticeNotSent:
            messages.error(
                request,
                "The rejection e-mail could not be sent. The notice stays open: try again, or "
                "skip it for now.",
            )
            return False
        return True
