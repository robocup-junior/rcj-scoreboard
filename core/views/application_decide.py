"""Deciding volunteer applications: one from its row or page, several ticked at once, and the
acceptance emails, the last step at an international tournament. The rules are
``core.people.approval``; the lists are ``core.views.applications``."""

from dataclasses import dataclass, field
from functools import cached_property, partial
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import View

from core.archive import lock_tournament
from core.mail.volunteer_texts import (
    Purpose,
    acceptance_mails,
    queue,
    send_now,
    volunteer_mail,
)
from core.mixins import RoleRequiredMixin
from core.people.accommodation import set_block
from core.people.answers import plain_text
from core.people.applications import group_options, offered_roles
from core.people.approval import (
    EXEC,
    LEAGUE,
    A,
    Outcome,
    Refused,
    changed_message,
    decide,
    offer_changed_message,
    rights_changed_message,
    seen_state,
)
from core.people.approvers import (
    Viewer,
    approver_move,
    approves_any,
    deciding_regions,
    is_exec,
    loc_regions,
    viewer_rights,
    with_loc,
)
from core.people.group_sport import GENERAL
from core.people.groups import first_league, group_label, set_group, suggested_group
from core.people.models import Person
from core.people.referee_answers import may_see_answers
from core.people.withdraw import withdraw
from core.scopes import staff_snapshot
from core.web.nav import safe_next_url

#: The decision a form posts, and the action it asks for (``core.people.approval.TABLE``).
DECISIONS = {
    "approve": A.APPROVE,
    "choose": A.CHOOSE,
    "league": A.LEAGUE,
    "back": A.HAND_BACK,
    "ask": A.ASK,
    "decline": A.VETO,
    "lift": A.LIFT_VETO,
    "unlist": A.UNLIST,
    "withdraw": A.WITHDRAW,
}
#: The decisions that are worth nothing without a note, with what to say when it is missing.
NEEDS_NOTE = {
    A.ASK: "Write what you need to know.",
    A.HAND_BACK: "Write why you hand the application back.",
    A.WITHDRAW: "Write why you withdraw the volunteer: they read it in the email.",
}
NOTE_MAX = 2000
#: The decisions that put the person in a group.
PLACES = (A.APPROVE, A.CHOOSE, A.LEAGUE)


@dataclass
class Decided:
    """One decision that was made: whom it was about, what it did and the unsaved mails."""

    person: Person
    action: str
    outcome: Outcome | None
    mails: list = field(default_factory=list)


def decide_application(request, tournament_pk, target, action, *, note="", message="", **posted):
    """Make ``action`` on ``target``'s application as ``request``'s user, or raise ``Refused``.

    Under the tournament lock it works out again who the caller is to this application. When the
    application changed since the page showed it (``posted["seen"]``), or what the caller may do
    with it did, nothing happens. ``message`` is an organizer's own words in the acceptance email.
    """
    if action in NEEDS_NOTE and not note:
        raise Refused(NEEDS_NOTE[action])
    user = request.user
    with transaction.atomic():
        tournament = lock_tournament(tournament_pk)
        person = Person.objects.select_for_update(no_key=True).filter(pk=target.pk).first()
        if person is None:
            raise Refused(f"The application from {target.full_name} was already decided.")
        person.tournament = tournament
        if posted.get("seen") != seen_state(person, tournament.approval_mode):
            raise Refused(changed_message(person))
        # Who the caller is to the application now: the check before the lock read their groups
        # and roles as they were then.
        staff = staff_snapshot(user, tournament)
        seat = viewer_rights(user, tournament, staff, person).seat
        if not seat:
            raise Refused(rights_changed_message(person))
        move = approver_move(user, tournament, staff, person, action)
        if action == A.WITHDRAW:
            return Decided(
                person, action, None, [withdraw(person, seat=seat, actor=user, note=note)]
            )
        if (action in PLACES and not person.chosen_at) or action == A.LEAGUE:
            _place(person, tournament, staff, seat, action, posted)
        outcome = decide(
            person,
            move,
            actor=user,
            roles=_picked(user, person, tournament, posted) if action == A.APPROVE else (),
            sees_answers=may_see_answers(staff),
            note=note,
        )
        if action in (A.APPROVE, A.CHOOSE) and seat == EXEC and "block" in posted:
            set_block(person, posted["block"])
        return Decided(person, action, outcome, _mails(person, action, outcome, note, message))


def _place(person, tournament, staff, seat, action, posted):
    """Put ``person`` in the posted ``group``, else (nothing was shown) in the suggested one, and
    for a league committee in the first league they chose. A committee's group is one of its own
    leagues or its whole sport, and an application is only sent to a league or a whole sport."""
    leagues = list(tournament.leagues.all())
    value = posted.get("group", "")
    if not posted.get("group_shown"):
        suggest = first_league if action == A.LEAGUE else suggested_group
        value = value or suggest(person, leagues)
        if not value and not leagues:
            value = GENERAL
    allowed = {key for key, _label in group_options(tournament, staff, seat, leagues)}
    if action == A.LEAGUE:
        allowed.discard(GENERAL)
    if value not in allowed or not set_group(person, value, leagues):
        raise Refused(
            f"Pick a league for {person.full_name}."
            if action == A.LEAGUE or seat == LEAGUE
            else f"Pick a group for {person.full_name}: a league or General Volunteers."
        )


def _picked(user, person, tournament, posted):
    """The posted roles, which the caller may still give (else ``Refused``)."""
    wanted = posted.get("roles") or ()
    offered = {str(role.pk): role for role in offered_roles(user, tournament)} if wanted else {}
    if any(pk not in offered for pk in wanted):
        raise Refused(offer_changed_message(person))
    return [offered[pk] for pk in dict.fromkeys(wanted)]


def _mails(person, action, outcome, note, message) -> list:
    """The unsaved mails ``action`` sends the volunteer. "Not accepted" is not one of them: an
    organizer reads it first. Choosing tells them nothing yet."""
    if outcome.accepted:
        return acceptance_mails(
            person,
            outcome.newly,
            group=group_label(person),
            message=message,
        )
    fill = partial(volunteer_mail, person.tournament, reader=person, applicant=person)
    if action == A.ASK:
        return [fill(Purpose.INFO_NEEDED, question=note)]
    return []


def _committee(person) -> str:
    """The committee ``person``'s application is with: "Rescue Line league committee", or
    "Rescue committee" for the whole sport."""
    return f"{group_label(person)} {'league ' if person.group_league_id else ''}committee"


class _ApplicationDeciderMixin(RoleRequiredMixin):
    """One application (``target``) and who the caller is to it (``viewer``,
    ``core.people.approvers.viewer_rights``): someone who decides it."""

    @cached_property
    def target(self) -> Person:
        """The person of the URL, of this tournament only. A missing or foreign pk is a 404 for
        the organizers, who decide every application. Anyone else gets the refusal a person of
        the tournament they do not decide would give them, so the answer does not say whose pk
        it is: a committee is refused the same way for another sport's applicant."""
        person = self.tournament.people.filter(pk=self.kwargs["pk"]).first()
        if person is None:
            if is_exec(self.staff):
                raise Http404
            raise PermissionDenied(self.permission_denied_message())
        return person

    @cached_property
    def viewer(self) -> Viewer:
        return viewer_rights(self.request.user, self.tournament, self.staff, self.target)

    def has_required_role(self, user, tournament) -> bool:
        return bool(self.viewer.seat)

    def permission_denied_message(self) -> str:
        return (
            "Only the organizers, the league committee the application is with and the LOC of "
            "the volunteer's region can decide a volunteer application."
        )

    def _home(self, tab="applications") -> str:
        """Where to go when the posting page sent no ``next``: the applications ``tab``."""
        return reverse(f"tournament:{tab}", kwargs={"slug": self.tournament.slug})

    def _back(self):
        """Back to the page that posted, if its ``next`` is safe; else :meth:`_home`."""
        return redirect(safe_next_url(self.request) or self._home())


class ApplicationDecideView(_ApplicationDeciderMixin, View):
    """POST ``decision`` (:data:`DECISIONS`) and ``seen`` on one application the caller may
    decide (:func:`decide_application`). It also works in a tournament whose volunteers now apply
    in the slot manager.

    ``approve`` and ``choose`` pick the person's ``group`` and ``league`` the league whose
    committee gets the application; ``ask``, ``back`` and ``withdraw`` carry a ``note``. The roles
    come later, on the Groups page; ``roles`` (role ids, with ``roles_shown``) still gives some
    with an approval. Mail goes out once the decision is saved.
    """

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        action = DECISIONS.get(request.POST.get("decision"))
        if action is None:
            return self._back()
        posted = {name: request.POST.get(name, "") for name in ("seen", "group", "group_shown")}
        if request.POST.get("roles_shown"):
            posted["roles"] = request.POST.getlist("roles")
        if "accommodation_block" in request.POST:
            posted["block"] = request.POST["accommodation_block"]
        try:
            done = decide_application(
                request,
                self.tournament.pk,
                self.target,
                action,
                note=plain_text(request.POST.get("note"), NOTE_MAX),
                **posted,
            )
        except Refused as exc:
            messages.info(request, str(exc))
            return self._back()
        sent = [send_now(mail) for mail in done.mails]
        self._tell(done, all(sent))
        if action == A.VETO:
            return self._to_rejection(done.person)
        return self._back()

    def _tell(self, done, sent):
        """Say what happened to the decider."""
        person = done.person
        name, group = person.full_name, group_label(person)
        if done.action == A.HAND_BACK:
            local = with_loc(person, deciding_regions(person.tournament))
            to = "LOC" if local else "organizers"
        text = {
            A.APPROVE: f"Accepted {name} for {group}.",
            A.CHOOSE: f"Accepted {name} for {group}. The acceptance email is not sent yet.",
            A.LEAGUE: f"Sent {name} to the {_committee(person)}.",
            A.HAND_BACK: f"Handed {name} back to the {to if done.action == A.HAND_BACK else ''}.",
            A.ASK: f"Asked {name} for more information.",
            A.UNLIST: f"Moved {name} off the waiting list. The application is under To vet now.",
            A.VETO: f"{name} is not accepted. Check the email before it goes out.",
            A.LIFT_VETO: f"Reopened the application from {name}.",
            A.WITHDRAW: f"Withdrew {name}.",
        }[done.action]
        messages.success(self.request, text)
        if not sent:
            messages.warning(self.request, f"The email to {name} could not be sent.")
        for warning in done.outcome.warnings if done.outcome else ():
            messages.warning(self.request, warning)

    def _to_rejection(self, person):
        """On to the "Not accepted" email of the decision just made, which an organizer sends or
        skips; it returns to the page the decision came from."""
        url = reverse(
            "tournament:application_rejection",
            kwargs={"slug": self.tournament.slug, "pk": person.pk},
        )
        back = safe_next_url(self.request)
        return redirect(f"{url}?{urlencode({'next': back})}" if back else url)


class ApplicationsDecideView(RoleRequiredMixin, View):
    """POST one ``decision`` on every ticked application (``people``), each checked on its own
    against what its row showed (``seen-<pk>``, :func:`decide_application`): ``league`` sends them
    to a league committee (``group``; empty: the first league each of them chose), ``choose``
    accepts them for the league they are with, ``approve`` sends the acceptance emails, with
    the ``message`` in each, and ``unlist`` moves them off the waiting list. One that is refused stops none of the others."""

    required_role = "the organizers, the league committees and the LOC"
    http_method_names = ["post"]
    ACTIONS = {
        "league": A.LEAGUE,
        "choose": A.CHOOSE,
        "approve": A.APPROVE,
        "unlist": A.UNLIST,
    }

    def has_required_role(self, user, tournament) -> bool:
        return approves_any(self.staff, partial(loc_regions, user, tournament))

    def post(self, request, *args, **kwargs):
        action = self.ACTIONS.get(request.POST.get("decision"))
        people = self.tournament.people.filter(
            pk__in=[pk for pk in request.POST.getlist("people") if pk.isdecimal()]
        )
        group = request.POST.get("group", "")
        done, refused = 0, []
        for person in people.order_by("applied_at", "id") if action else ():
            try:
                made = decide_application(
                    request,
                    self.tournament.pk,
                    person,
                    action,
                    message=plain_text(request.POST.get("message"), NOTE_MAX),
                    seen=request.POST.get(f"seen-{person.pk}"),
                    group=group,
                )
            except Refused as exc:
                refused.append(str(exc))
                continue
            done += 1
            for mail in made.mails:  # many at once: the notifier sends them
                queue(mail)
        self._tell(action, done, refused)
        return redirect(
            safe_next_url(request)
            or reverse("tournament:applications", kwargs={"slug": self.tournament.slug})
        )

    def _tell(self, action, done, refused):
        if action is None or not (done or refused):
            messages.info(self.request, "Tick at least one volunteer.")
            return
        people = f"{done} volunteer{'' if done == 1 else 's'}"
        if done:
            text = {
                A.LEAGUE: f"Sent {people} to a league committee.",
                A.CHOOSE: f"Accepted {people}. The acceptance emails are not sent yet.",
                A.APPROVE: f"Accepted {people}. The acceptance emails are on their way.",
                A.UNLIST: f"Moved {people} off the waiting list. The applications are under To vet now.",
            }[action]
            messages.success(self.request, text)
        for text in refused:
            messages.warning(self.request, text)
