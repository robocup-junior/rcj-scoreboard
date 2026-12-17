"""The Volunteer applications page (People): the tabs Waiting, Held, Accepted and Rejected over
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

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.activity.audit import audit_context
from core.archive import TournamentArchived, lock_tournament
from core.calendar.hours import availability_days, day_label
from core.forms.application_rules import ApplicationRulesForm
from core.forms.response_times import ResponseTimesForm
from core.mail.volunteer_texts import (
    NoticeNotSent,
    acceptance_mails,
    address,
    open_rejection_notices,
    rejection_text,
    send_now,
    send_rejection_notice,
    skip_rejection_notice,
)
from core.mixins import CapabilityRequiredMixin, RoleRequiredMixin, archived_response
from core.models import League, PendingToast
from core.people.accommodation import set_block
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
    give_picked_roles,
    hold_roles,
    hold_steps,
    plan,
    record,
)
from core.people.approval_models import ApprovalMode, PersonComment
from core.people.approvers import approver_move, notice_handlers, notify_hold
from core.people.availability import availability_lines, day_picks, whole_day_hours
from core.people.comments import add_comment
from core.people.consent import current_notice, own_text
from core.people.drafts import unsent_drafts
from core.people.models import REFEREE_WISH, VOLUNTEER_WISH, Person
from core.people.nav import APPLICATION_TABS, APPLICATIONS_LIST
from core.people.notice_mail import notice_mail_recipients
from core.people.referee_answers import answer_names, describe, keep_decided, may_see_answers
from core.people.retract import application_email, markers_by_email
from core.people.role_rules import role_warnings
from core.people.service import GENERAL_GROUP_LABEL
from core.people.slot_manager import SlotManagerNoticeMixin
from core.people.todo import open_count
from core.people.updates import keep_application
from core.people.wish_groups import wish_groups
from core.roles import SPORTS_ORDERED, Cap, Sport
from core.views.application_panels import mark_rows
from core.views.application_settings import group_purposes
from core.views.volunteer_form import _decision_toast_text, approve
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

#: The decision a form posts, and the step it asks for.
DECISIONS = {"approve": A.APPROVE, "decline": A.VETO, "lift": A.LIFT_VETO}

TAB_STATUS = {
    "waiting": (Person.Status.APPLIED,),
    "held": (Person.Status.HELD,),
    "approved": (Person.Status.APPROVED,),
    "declined": (Person.Status.DECLINED,),
}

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
        # Organizers, committees and volunteers of the application's sport (Ruling AW).
        rows = decidable_applications(
            self.request.user, self.tournament, self.staff, people.order_by("applied_at", "id")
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
    count = partial(decidable_count, view.request.user, tournament.slug, view.staff)
    counts = {
        "waiting": count(where=Q(status=Person.Status.APPLIED)),
        "held": held_count(view),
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
    (saved by ``core.views.staff.JoinSettingsView``), the tournament's own privacy notice and
    the past tournaments a volunteer can tick."""

    template_name = "people/applications_settings.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        organizer = self.holds(Cap.TOURNAMENT_SETTINGS)
        return super().get_context_data(
            tabs=application_tabs(self, "settings"),
            volunteer_events=self.tournament.volunteer_events.all(),
            is_organizer=organizer,
            rules_form=ApplicationRulesForm(instance=self.tournament) if organizer else None,
            times_form=ResponseTimesForm(instance=self.tournament) if organizer else None,
            notice_own=own_text(self.tournament) if organizer else "",
            notice_shown=current_notice(self.tournament) if organizer else None,
            notice_mail_count=len(notice_mail_recipients(self.tournament)) if organizer else 0,
            approval_groups=self.tournament.approval_groups.prefetch_related("members__user"),
            draft_count=unsent_drafts(self.tournament).count(),
            group_purposes=group_purposes(),
            **kwargs,
        )


def _notify_requester(person, *, level, text):
    """The applicant's in-app toast, on their account (a person without one gets none)."""
    if person.user is not None:
        PendingToast.objects.create(recipient=person.user, level=level, text=text)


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
            "Only the tournament's organizers, the league organizers of the wished league's sport "
            "and (if the organizers allow it) its other volunteers can decide a volunteer "
            "application."
        )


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


class ApplicationDecideView(_ApplicationDeciderMixin, SlotManagerNoticeMixin, View):
    """POST ``decision=approve|decline|lift`` on one application the caller may decide.

    Where the application goes is ``core.people.approval``: in regular mode ``approve`` accepts
    a waiting applicant; in international mode it holds the application for the other side, and
    the other side's ``approve`` accepts it. ``decline`` vetoes a waiting or held applicant and
    ``lift`` lifts a veto. A peer only approves a waiting applicant.

    The step that accepts gives the roles in the same step: ``roles`` (role ids; ``roles_shown``
    says the picker was posted, else the picker's pre-filled roles apply), of which only those
    the picker offered are given. The applicant then gets one mail: the texts of the new roles,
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
        newly, warnings = [], []
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                person = Person.objects.select_for_update().filter(pk=self.target.pk).first()
                if person is None:
                    raise Refused(
                        f"The application from {self.target.full_name} was already decided."
                    )
                move, held_roles, hold = self._plan(person, action), [], None
                if move.action == A.CONFIRM:
                    # Read before ``record`` accepts it: the step that started the hold.
                    hold = hold_steps([person]).get(person.pk)
                elif move.action == A.APPROVE and move.status == Person.Status.HELD:
                    # If nobody confirms or vetoes it, the hold runs out into this approval:
                    # its roles are given then.
                    held_roles = self._picked(person)
                    if not held_roles:
                        raise Refused(
                            "Tick at least one role: the ticked roles are given if the hold "
                            "runs out."
                        )
                    warnings = role_warnings(person, held_roles)
                # ``record`` refuses a move planned from a state that is gone, so it runs before
                # anything else is written: a double click or a second decider changes nothing.
                decided = record(
                    person, move, actor=request.user, warnings=warnings, roles=held_roles
                )
                accepted = person.status == Person.Status.APPROVED
                if accepted:
                    newly = self._approve(person, hold)
                    # A fellow volunteer sees no age, English level or qualification value.
                    shown = newly if self.decider != PEER else []
                    if warnings := role_warnings(person, shown):
                        decided.warnings = warnings
                        decided.save(update_fields=["warnings"])
                elif person.status == Person.Status.HELD:
                    notify_hold(person, decided)
        except Refused as exc:
            messages.info(request, str(exc))
            return self._back()
        if decided.action == A.VETO:
            messages.info(request, f"Vetoed the application from {person.full_name}.")
            if self.decider in (HOST_OR_COMMITTEE, GROUP):
                return self._to_rejection(person)
        elif decided.action == A.LIFT_VETO:
            messages.info(request, f"Lifted the veto on the application from {person.full_name}.")
        elif not accepted:
            messages.info(
                request,
                f"Approved {person.full_name} for now. A volunteer of the other side has "
                f"{self.tournament.approval_hold_hours} hours to confirm it; otherwise it is "
                "accepted with the roles you ticked when the hold runs out.",
            )
            for text in warnings:
                messages.warning(request, text)
        else:
            self._tell_accepted(person, newly, warnings)
        return self._back()

    def _plan(self, person, action) -> Move:
        """The move ``action`` makes on ``person`` for this decider, or ``Refused``."""
        tournament, now = self.tournament, timezone.now()
        if self.decider != PEER:
            return approver_move(self.request.user, tournament, self.staff, person, action, now=now)
        return plan(
            person,
            A.PEER_APPROVE if action == A.APPROVE else action,
            mode=tournament.approval_mode,
            peer=True,
            now=now,
            hold_hours=tournament.approval_hold_hours,
        )

    def _approve(self, person, hold=None):
        """Finish the acceptance of ``person`` and give the picked roles; returns the roles
        newly given. ``hold``: on a confirmation, the approve step that held the application;
        the roles it picked are offered too and, when kept, given as its approver's."""
        actor = self.request.user
        approve(
            person,
            decided_by=actor,
            disciplines=person.join_link.join_disciplines if person.join_link_id else (),
        )
        # Any decider saw the application as it is now: what changes later is "updated".
        keep_application(person)
        if may_see_answers(self.staff):
            # Only organizers and the Soccer committee read the referee answers: a Rescue or
            # OnStage committee's decision leaves those rows for them.
            keep_decided(person)
        if self.decider != PEER and "accommodation_block" in self.request.POST:
            set_block(person, self.request.POST["accommodation_block"])
        held = hold_roles(self.tournament, [hold]).get(person.pk, []) if hold else []
        roles = self._picked(person, held)
        kept = [role for role in roles if role in held]
        added = [role for role in roles if role not in held]
        with audit_context(additional_data={"reason": "volunteer application approved"}):
            newly = give_picked_roles(person, kept, by=hold.actor) if kept else []
            return newly + give_picked_roles(person, added, by=actor)

    def _picked(self, person, held=()):
        """The posted roles the picker offered; without a posted picker, its pre-filled ones.
        ``held``: on a confirmation, the roles the hold started with, offered and pre-filled
        instead (``confirm_offer``)."""
        offered = offered_roles(self.request.user, self.tournament, self.decider, person)
        if held:
            offered = confirm_offer(offered, held)
        post = self.request.POST
        if post.get("roles_shown"):
            return picked_roles(post.getlist("roles"), offered)
        if held:
            return list(held)
        defaults = decision_defaults(self.tournament, self.decider)
        return prefilled_roles(person, offered, defaults, every_wish=self.decider == GROUP)

    def _to_rejection(self, person):
        """On to the rejection e-mail of the veto just made, which an approver sends or skips;
        it returns to the page the veto came from."""
        url = reverse(
            "tournament:application_rejection",
            kwargs={"slug": self.tournament.slug, "pk": person.pk},
        )
        back = safe_next_url(self.request)
        return redirect(f"{url}?{urlencode({'next': back})}" if back else url)

    def _back(self):
        """Back to the page that posted; else to Volunteer applications for those who see it,
        else the dashboard."""
        if back := safe_next_url(self.request):
            return redirect(back)
        if Cap.STAFF_GRANT in self.staff.caps():
            return redirect("tournament:applications", slug=self.tournament.slug)
        return redirect("tournament:dashboard", slug=self.tournament.slug)

    def _tell_accepted(self, person, newly, warnings):
        """Tell the applicant (a toast and one mail per text) and the decider."""
        referee = (
            person.offers_to_referee
            and self.tournament.referees.filter(person=person, active=True).exists()
        )
        _notify_requester(
            person,
            level=PendingToast.Level.SUCCESS,
            text=_decision_toast_text(self.tournament, Person.Status.APPROVED, referee=referee),
        )
        for mail in acceptance_mails(person, newly):
            send_now(mail)
        messages.success(
            self.request,
            f"Approved {person.full_name}: now a volunteer"
            + (" and a referee." if referee else "."),
        )
        for text in warnings:
            messages.warning(self.request, text)


def _return_to(request, tournament):
    """Back to the page that posted, if its ``next`` is safe, else to the applications list."""
    url = reverse("tournament:applications", kwargs={"slug": tournament.slug})
    return redirect(safe_next_url(request) or url)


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
            return _return_to(request, self.tournament)
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                add_comment(self.target, request.user, self.staff, body, visibility)
        except PermissionDenied as exc:
            messages.error(request, str(exc))
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        return _return_to(request, self.tournament)


class ApplicationRejectionView(_ApplicationApproverMixin, TemplateView):
    """The rejection e-mail of one declined application (``core.mail.volunteer_texts``). GET
    shows its text for editing. POST ``action=send`` sends the approver's ``subject`` and
    ``body``; ``action=skip`` keeps it as a to-do, with the ``skip_note`` why and, in
    ``skip_asked``, another approver asked to look. Nothing reaches the applicant until an
    approver sends it, and a notice whose mail did not go out stays open."""

    template_name = "people/application_rejection.html"
    http_method_names = ["get", "post"]

    def _notice(self):
        return open_rejection_notices(self.tournament).filter(person=self.target).first()

    def _handlers(self) -> list:
        """Whom a skip may ask to look: the others who may act on this notice."""
        mine = self.request.user.pk
        return [user for user in notice_handlers(self.tournament, self.target) if user.pk != mine]

    def _editor(self, notice, subject, body, *, note: str, asked: str):
        rejected = reverse(
            "tournament:applications_declined", kwargs={"slug": self.tournament.slug}
        )
        return self.render_to_response(
            self.get_context_data(
                person=self.target,
                notice=notice,
                to=address(self.target),
                subject=subject,
                body=body,
                note=note,
                asked=asked,
                handlers=[(str(u.pk), u.get_full_name() or u.email) for u in self._handlers()],
                back=safe_next_url(self.request) or rejected,
            )
        )

    def get(self, request, *args, **kwargs):
        notice = self._notice()
        if notice is None:
            messages.info(request, "No rejection notice is waiting for this applicant.")
            return _return_to(request, self.tournament)
        text = rejection_text(self.tournament)
        asked = str(notice.skip_asked_id or "")
        return self._editor(
            notice, text.subject, text.html_body, note=notice.skip_note, asked=asked
        )

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        note = (request.POST.get("skip_note") or "").strip()[:500]
        picked = request.POST.get("skip_asked") or ""
        asked = None
        if action == "skip" and picked:
            asked = next((u for u in self._handlers() if str(u.pk) == picked), None)
            if asked is None:
                messages.error(request, "Choose someone who handles this rejection notice.")
                return self._editor(
                    self._notice(),
                    request.POST.get("subject", ""),
                    request.POST.get("body", ""),
                    note=note,
                    asked="",
                )
        skipped = False
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                decision = self._notice()
                if decision is not None and action == "skip":
                    skipped = skip_rejection_notice(
                        decision, by=request.user, note=note, asked=asked
                    )
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        if decision is None:
            messages.error(request, "No rejection notice is waiting for this applicant.")
        elif action == "skip":
            if skipped:
                messages.success(request, "Skipped the rejection notice.")
        elif action == "send":
            # Sent once the tournament lock is let go, so a slow mail server holds up nobody
            # else; the notice's own row lock still lets only one of two approvers send it.
            if not self._send(request, decision):  # keep what was typed
                return self._editor(
                    decision,
                    request.POST.get("subject", ""),
                    request.POST.get("body", ""),
                    note=note,
                    asked=picked,
                )
        else:
            messages.error(request, "Choose send or skip.")
        return _return_to(request, self.tournament)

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
        except NoticeNotSent:
            messages.error(
                request,
                "The rejection e-mail could not be sent. The notice stays open: try again, or "
                "skip it for now.",
            )
            return False
        return True
