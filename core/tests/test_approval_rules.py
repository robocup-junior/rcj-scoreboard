"""The application transition table (``core.people.approval``) in both approval modes."""

import datetime
from types import SimpleNamespace

import pytest
from django.urls import reverse

from core.models import RoleAssignment
from core.people.applications import record_application
from core.people.approval import Refused, plan
from core.people.approval_models import ApplicationDecision, ApprovalMode, Side
from core.people.models import Person
from core.tests.factories import RoleFactory, make_applicant

A = ApplicationDecision.Action
S = Person.Status
NOW = datetime.datetime(2026, 5, 1, 12, tzinfo=datetime.UTC)
LATER = NOW + datetime.timedelta(hours=48)
LOCAL, INTL = Side.LOCAL.value, Side.INTERNATIONAL.value
REGULAR, INTERNATIONAL = ApprovalMode.REGULAR.value, ApprovalMode.INTERNATIONAL.value


def _person(status=S.APPLIED, held="", vetoed="", hold_until=None):
    return SimpleNamespace(status=status, held_side=held, vetoed_side=vetoed, hold_until=hold_until)


def _plan(person, action, mode=REGULAR, sides=frozenset({LOCAL}), **kwargs):
    return plan(
        person,
        action,
        mode=mode,
        sides=sides,
        approver=True,
        now=NOW,
        hold_hours=48,
        **kwargs,
    )


def test_regular_approval_accepts_a_waiting_application():
    move = _plan(_person(), A.APPROVE)
    assert (move.status, move.held_side, move.hold_until) == (S.APPROVED, "", None)
    assert move.action == A.APPROVE


def test_international_approval_holds_it_for_the_other_side():
    move = _plan(_person(), A.APPROVE, mode=INTERNATIONAL)
    assert (move.status, move.held_side, move.hold_until) == (S.HELD, LOCAL, LATER)


def test_international_approval_needs_a_side_to_hold_for():
    with pytest.raises(Refused, match="no side"):
        _plan(_person(), A.APPROVE, mode=INTERNATIONAL, sides=frozenset())


def test_the_other_side_confirms_a_hold():
    held = _person(S.HELD, held=LOCAL, hold_until=LATER)
    move = _plan(held, A.APPROVE, mode=INTERNATIONAL, sides=frozenset({INTL}))
    assert (move.status, move.action, move.side) == (S.APPROVED, A.CONFIRM, INTL)


def test_the_side_that_held_it_cannot_confirm_it():
    held = _person(S.HELD, held=LOCAL, hold_until=LATER)
    with pytest.raises(Refused, match="other side"):
        _plan(held, A.APPROVE, mode=INTERNATIONAL, sides=frozenset({LOCAL}))


def test_the_volunteer_who_held_it_cannot_confirm_it():
    held = _person(S.HELD, held=LOCAL, hold_until=LATER)
    with pytest.raises(Refused, match="cannot confirm"):
        _plan(held, A.APPROVE, mode=INTERNATIONAL, sides=frozenset({INTL}), same_user=True)


def test_a_hold_accepts_once_it_runs_out():
    move = _plan(_person(S.HELD, held=LOCAL, hold_until=NOW), A.HOLD_EXPIRED, mode=INTERNATIONAL)
    assert move.status == S.APPROVED
    with pytest.raises(Refused, match="not run out"):
        _plan(_person(S.HELD, held=LOCAL, hold_until=LATER), A.HOLD_EXPIRED, mode=INTERNATIONAL)


def test_a_regular_veto_declines_with_no_side():
    move = _plan(_person(), A.VETO)
    assert (move.status, move.vetoed_side, move.hold_until) == (S.DECLINED, "", None)


def test_an_international_veto_keeps_the_hold_and_records_the_vetoing_side():
    held = _person(S.HELD, held=LOCAL, hold_until=LATER)
    move = _plan(held, A.VETO, mode=INTERNATIONAL, sides=frozenset({INTL}))
    assert (move.status, move.held_side, move.vetoed_side) == (S.DECLINED, LOCAL, INTL)


def test_a_declined_application_takes_no_further_approval_or_veto():
    for action in (A.APPROVE, A.VETO):
        with pytest.raises(Refused, match="already decided"):
            _plan(_person(S.DECLINED), action)


def test_only_the_side_that_vetoed_lifts_the_veto():
    declined = _person(S.DECLINED, vetoed=INTL)
    with pytest.raises(Refused, match="vetoed"):
        _plan(declined, A.LIFT_VETO, mode=INTERNATIONAL, sides=frozenset({LOCAL}))
    move = _plan(declined, A.LIFT_VETO, mode=INTERNATIONAL, sides=frozenset({INTL}))
    assert (move.status, move.hold_until) == (S.APPLIED, None)


def test_lifting_a_veto_on_a_held_application_holds_it_again():
    declined = _person(S.DECLINED, held=LOCAL, vetoed=INTL)
    move = _plan(declined, A.LIFT_VETO, mode=INTERNATIONAL, sides=frozenset({INTL}))
    assert (move.status, move.held_side, move.hold_until) == (S.HELD, LOCAL, LATER)


def test_a_volunteer_may_only_approve_a_waiting_application_even_internationally():
    move = plan(_person(), A.PEER_APPROVE, mode=INTERNATIONAL, peer=True, now=NOW, hold_hours=48)
    assert move.status == S.APPROVED
    with pytest.raises(Refused, match="only approve"):
        plan(_person(), A.VETO, mode=REGULAR, peer=True, now=NOW, hold_hours=48)
    with pytest.raises(Refused, match="only approve"):
        plan(
            _person(S.HELD, held=LOCAL, hold_until=LATER),
            A.PEER_APPROVE,
            mode=INTERNATIONAL,
            peer=True,
            now=NOW,
            hold_hours=48,
        )


def test_a_person_who_is_no_approver_cannot_decide():
    with pytest.raises(Refused, match="Only the approvers"):
        plan(_person(), A.APPROVE, mode=REGULAR, approver=False, now=NOW, hold_hours=48)
    with pytest.raises(Refused, match="Only the approvers"):
        _plan(_person(), A.PEER_APPROVE)


@pytest.mark.django_db
class TestInternationalDecisions:
    @pytest.fixture(autouse=True)
    def _international(self, tournament):
        tournament.approval_mode = ApprovalMode.INTERNATIONAL
        tournament.save(update_fields=["approval_mode"])

    def _decide(self, client, tournament, person, decision):
        url = reverse(
            "tournament:application_decide", kwargs={"slug": tournament.slug, "pk": person.pk}
        )
        return client.post(url, {"decision": decision})

    def test_an_approval_holds_without_roles_until_another_volunteer_confirms(
        self, host_client, tournament
    ):
        person = make_applicant(tournament=tournament)
        self._decide(host_client, tournament, person, "approve")
        person.refresh_from_db()
        assert (person.status, person.held_side) == (S.HELD, LOCAL)
        assert not RoleAssignment.objects.filter(person=person).exists()
        # The same organizer approved it: a second approval does not confirm it.
        self._decide(host_client, tournament, person, "approve")
        person.refresh_from_db()
        assert person.status == S.HELD
        assert ApplicationDecision.objects.filter(person=person).count() == 1

    def test_a_decline_is_lifted_by_the_side_that_declined(self, host_client, tournament):
        person = make_applicant(tournament=tournament)
        self._decide(host_client, tournament, person, "decline")
        person.refresh_from_db()
        assert person.status == S.DECLINED
        self._decide(host_client, tournament, person, "lift")
        person.refresh_from_db()
        assert person.status == S.APPLIED
        actions = list(
            ApplicationDecision.objects.filter(person=person)
            .order_by("id")
            .values_list("action", flat=True)
        )
        assert actions == [A.VETO, A.LIFT_VETO]


@pytest.mark.django_db
class TestResubmission:
    def test_a_held_application_keeps_its_hold_when_it_is_sent_again(self, tournament):
        person = make_applicant(
            tournament=tournament, status=S.HELD, held_side=LOCAL, hold_until=LATER, decided_at=NOW
        )
        applied_at = person.applied_at
        record_application(
            tournament,
            person.user,
            first_name="Ada",
            last_name="Lovelace",
            wishes=[RoleFactory(tournament=tournament, name="Helper")],
        )
        person.refresh_from_db()
        assert (person.status, person.held_side, person.hold_until) == (S.HELD, LOCAL, LATER)
        assert (person.decided_at, person.applied_at) == (NOW, applied_at)
