"""The Volunteer applications page (People): three tabs over the applications the caller may
decide (``core.people.applications``), each its own URL, and the decision with its role picker.

Approving gives the picked roles in the same step: the picker starts with the first wish's role
(and the join link's roles, or the tournament's default roles); the server gives only roles the
picker offered. An approved person whose wishes changed (Ruling G) waits on the Approved tab;
saving their picker gives the roles and marks the change decided.
"""

import logging
import smtplib
from functools import cached_property

from django.contrib import messages
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.activity.audit import audit_context
from core.archive import TournamentArchived, lock_tournament
from core.calendar.hours import day_label, tournament_days
from core.mixins import CapabilityRequiredMixin, RoleRequiredMixin, archived_response
from core.models import League, PendingToast
from core.people.applications import (
    CHANGED,
    decidable_applications,
    decidable_count,
    decider_kind,
    decision_defaults,
    offered_roles,
    peer_sports,
    picked_roles,
    prefilled_roles,
    wishes_changed,
)
from core.people.availability import availability_lines, day_picks, whole_day_hours
from core.people.models import REFEREE_WISH, VOLUNTEER_WISH, Person
from core.people.nav import APPLICATION_TABS, APPLICATIONS_LIST
from core.people.referee_answers import answer_names, describe, keep_decided, may_see_answers
from core.people.service import GENERAL_GROUP_LABEL, give_role, notify_grant, set_status
from core.people.slot_manager import SlotManagerNoticeMixin
from core.people.updates import keep_application, referee_updated_ids
from core.roles import SPORTS_ORDERED, Cap, Sport
from core.views.volunteer_form import _decision_toast_text, approve, make_referee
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

logger = logging.getLogger(__name__)

TAB_STATUS = {
    "waiting": Person.Status.APPLIED,
    "approved": Person.Status.APPROVED,
    "declined": Person.Status.DECLINED,
}


class ApplicationListView(CapabilityRequiredMixin, SlotManagerNoticeMixin, TemplateView):
    """One tab of Volunteer applications (``tab``): the applications of its status that the
    caller may decide, the same rule as the sidebar badge. Approved lists only people who
    applied, never those an organizer added. The filter bar (name, wished sport, wished role,
    day) is one saved filter for all three tabs."""

    template_name = "people/applications.html"
    required_caps = Cap.STAFF_GRANT
    tab = "waiting"

    @cached_property
    def days(self) -> dict[str, str]:
        """``{ISO date: label}`` of the tournament's days."""
        return {day.isoformat(): day_label(day) for day in tournament_days(self.tournament)}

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

    def _rows(self) -> list[Person]:
        people = self.tournament.people.filter(status=TAB_STATUS[self.tab])
        if self.tab == "approved":
            # People who applied, and people an organizer added who sent wishes since.
            people = people.filter(Q(applied_at__isnull=False) | Q(wishes_changed_at__isnull=False))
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

    def _updated_count(self) -> int:
        """Approved people the caller may decide whose application is updated: changed since the
        last decision, or (for those who read the answers) a referee's answers with an open row."""
        changed = decidable_count(
            self.request.user, self.tournament.slug, self.staff, where=CHANGED
        )
        if not self.sees_referee_answers:
            return changed
        referees = self.tournament.people.filter(
            status=Person.Status.APPROVED, referee__isnull=False
        ).exclude(referee_answers={})
        return changed + sum(
            person.referee_updated and not person.wishes_changed
            for person in decidable_applications(
                self.request.user, self.tournament, self.staff, referees
            )
        )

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
            person.ranked_wishes = sorted(
                person.preferred_roles or [], key=lambda wish: wish["rank"]
            )
            person.availability_lines = availability_lines(person.day_picks)
            person.referee_card = (
                describe(person, answer_lookup)
                if answer_lookup and person.pk not in with_record
                else []
            )
            if person.updated and person.join_link_id:
                person.requested_roles = [role.label for role in person.join_link.roles.all()]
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
        changed = self._updated_count()
        tabs = application_tabs(self, self.tab)
        for item in tabs:
            if item["key"] == "approved" and changed:
                item["label"] = f"{item['label']} ({changed} updated)"
        ctx.update(
            tab=self.tab,
            tabs=tabs,
            changed_count=changed,
            people=people,
            sport_choices=list(sport_choices.items()),
            role_choices=[(label, [(n, n) for n in names]) for label, names in self.role_groups],
            day_choices=list(self.days.items()),
        )
        return ctx


def application_tabs(view, active) -> list[dict]:
    """The Volunteer applications tab bar; Settings only for organizers."""
    spec = APPLICATION_TABS
    if not view.holds(Cap.TOURNAMENT_VOLUNTEERS_MANAGE):
        spec = [tab for tab in spec if tab[0] != "settings"]
    return tab_items(view.request, spec, active, slug=view.tournament.slug)


class ApplicationSettingsView(CapabilityRequiredMixin, TemplateView):
    """The Settings tab of Volunteer applications (organizers): who may decide applications
    (saved by ``core.views.staff.JoinSettingsView``) and the past tournaments a volunteer can
    tick."""

    template_name = "people/applications_settings.html"
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            tabs=application_tabs(self, "settings"),
            volunteer_events=self.tournament.volunteer_events.all(),
            **kwargs,
        )


def _notify_requester(person, *, level, text, subject, body):
    """In-app toast plus a best-effort email to the applicant (to the person's e-mail when
    their account was deleted since they applied)."""
    user = person.user
    if user is not None:
        PendingToast.objects.create(recipient=user, level=level, text=text)
    email = user.email if user is not None else person.email
    if not email:
        return
    try:
        send_mail(subject=subject, message=body, from_email=None, recipient_list=[email])
    except (ValueError, smtplib.SMTPException, OSError) as exc:
        # The decision is saved and the toast carries it; a mail outage must not fail it.
        logger.warning(
            "send_mail failed for volunteer application %s notification: %s", person.pk, exc
        )


class _ApplicationDeciderMixin(RoleRequiredMixin):
    """Who may decide an application: organizers, the committees of the wished leagues' sports
    and, if the tournament allows it, its volunteers holding a role of a wished sport
    (``core.people.applications.decider_kind``, Ruling AW)."""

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


class ApplicationDecideView(_ApplicationDeciderMixin, SlotManagerNoticeMixin, View):
    """POST ``decision=approve|decline`` on one application the caller may decide.

    ``approve`` with ``roles`` (role ids; ``roles_shown`` says the picker was posted, else the
    picker's pre-filled roles apply) approves a waiting applicant and gives the roles in one
    step; on an approved person whose wishes changed (Ruling G) it gives the roles and marks the
    change decided. ``decline`` declines a waiting applicant. Only roles the picker offered are
    given, and the new ones are mailed once (Ruling W).
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        try:
            return self._decide(request)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)

    def _decide(self, request):
        decision = request.POST.get("decision")
        if decision not in ("approve", "decline"):
            return self._back(changed=False)
        changed, newly = False, []
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            # A double click, or a second decider at the same moment, finds it decided.
            person = Person.objects.select_for_update().filter(pk=self.target.pk).first()
            changed = (
                person is not None
                and decision == "approve"
                and person.status == Person.Status.APPROVED
                and (wishes_changed(person) or bool(referee_updated_ids(self.staff, [person])))
            )
            if person is None or not (person.status == Person.Status.APPLIED or changed):
                person = None
            elif decision == "approve":
                newly = self._approve(person, changed=changed)
            else:
                set_status(person, Person.Status.DECLINED, by=request.user)
        if person is None:
            messages.info(
                request, f"The application from {self.target.full_name} was already decided."
            )
            return self._back(changed=False)
        if decision == "decline":
            self._notify_denied(person)
            messages.info(request, f"Declined the application from {person.full_name}.")
            return self._back(changed=False)
        referee = (
            person.offers_to_referee
            and self.tournament.referees.filter(person=person, active=True).exists()
        )
        if not changed:
            self._notify_approved(person, referee=referee)
        # One mail for every role this save gave. On approval, the approval mail already says
        # they referee if they offered to: no grant mail for that role alone.
        covered = not changed and person.offers_to_referee
        mailed = newly if any(not (covered and role.is_referee) for role in newly) else []
        recipient = person.user if person.user_id is not None else person
        if mailed and recipient.email:
            notify_grant(request, recipient, self.tournament, [role.label for role in mailed])
        if changed:
            messages.success(request, f"Saved the roles of {person.full_name}.")
        else:
            messages.success(
                request,
                f"Approved {person.full_name}: now a volunteer"
                + (" and a referee." if referee else "."),
            )
        return self._back(changed=changed)

    def _approve(self, person, *, changed):
        """Approve ``person`` (or mark their changed wishes decided) and give the picked roles;
        returns the roles newly given."""
        actor = self.request.user
        if changed:
            person.decided_by, person.decided_at = actor, timezone.now()
            person.wishes_changed_at = None
            person.save(update_fields=["decided_by", "decided_at", "wishes_changed_at"])
        else:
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
        roles = self._picked(person)
        if person.user_id is not None and not person.user.is_active:
            return []  # a deactivated account gets no roles
        newly = []
        with audit_context(additional_data={"reason": "volunteer application approved"}):
            for role in roles:
                if role.is_referee and not role.league_id:
                    # Every refereeing wish is a league they want (the ranks say no "can only");
                    # a Referee wish naming no league: every soccer league, as on Everyone.
                    leagues = person.wish_leagues(REFEREE_WISH) or None
                    newly += make_referee(person, leagues, leagues, by=actor, actor=actor)
                elif give_role(person, role, by=actor)[1]:
                    newly.append(role)
        return newly

    def _picked(self, person):
        """The posted roles the picker offered; without a posted picker, its pre-filled ones."""
        offered = offered_roles(self.request.user, self.tournament, self.decider, person)
        post = self.request.POST
        if post.get("roles_shown"):
            return picked_roles(post.getlist("roles"), offered)
        return prefilled_roles(person, offered, decision_defaults(self.tournament, self.decider))

    def _back(self, *, changed):
        """Back to where the decision was made: Volunteer applications (the Approved tab for
        changed wishes) for those who see it, else the dashboard."""
        if Cap.STAFF_GRANT in self.staff.caps():
            name = "tournament:applications_approved" if changed else "tournament:applications"
            return redirect(name, slug=self.tournament.slug)
        return redirect("tournament:dashboard", slug=self.tournament.slug)

    def _notify_approved(self, person, *, referee):
        tournament = self.tournament
        role = "referee" if referee else "volunteer"
        page = "tournament:my_matches" if referee else "tournament:volunteer_form"
        destination = self.request.build_absolute_uri(
            reverse(page, kwargs={"slug": tournament.slug})
        )
        detail = (
            "now on its referee list. Your matches will show up here:"
            if referee
            else "now a volunteer. View your request here:"
        )
        _notify_requester(
            person,
            level=PendingToast.Level.SUCCESS,
            text=_decision_toast_text(tournament, Person.Status.APPROVED, referee=referee),
            subject=f"You are a {role} at {tournament.name}",
            body=(
                f"Your request to volunteer at {tournament.name} was approved, and you are "
                f"{detail}\n{destination}\n"
            ),
        )

    def _notify_denied(self, person):
        tournament = self.tournament
        body = f"Your request to volunteer at {tournament.name} was declined.\n"
        if tournament.accepts_volunteer_requests:
            # The same offer the volunteer page makes after a decline.
            volunteer_url = self.request.build_absolute_uri(
                reverse("tournament:volunteer_form", kwargs={"slug": tournament.slug})
            )
            body += f"You can send a new request here:\n{volunteer_url}\n"
        else:
            body += "Contact the organizers for details.\n"
        _notify_requester(
            person,
            level=PendingToast.Level.WARNING,
            text=_decision_toast_text(tournament, Person.Status.DECLINED),
            subject=f"Volunteer request declined: {tournament.name}",
            body=body,
        )
