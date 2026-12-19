"""The application transition table (``core.people.approval``) in both approval modes, who holds
which side (``core.people.approvers``), and the decide view on top of them."""

import datetime
from types import SimpleNamespace

import pytest
from django.contrib.messages import get_messages
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import Purpose
from core.models import PendingToast, RoleAssignment
from core.models.hours import tournament_tz
from core.people.applications import GROUP, add_role_picks, record_application
from core.people.approval import Refused, Rejected, held_by, plan, record
from core.people.approval_models import (
    ApplicationDecision,
    ApprovalGroup,
    ApprovalGroupMember,
    ApprovalMode,
    Side,
)
from core.people.approvers import approver_sides
from core.people.models import Person
from core.people.service import set_status
from core.scopes import staff_snapshot
from core.tests.factories import (
    PersonFactory,
    RoleFactory,
    UserFactory,
    group_member,
    make_applicant,
)
from soccer.models import Referee
from tests.helpers import decide_data, make_caller, shown_rules, submitted

A = ApplicationDecision.Action
S = Person.Status
Notice = ApplicationDecision.NoticeState
NOW = datetime.datetime(2026, 5, 1, 12, tzinfo=datetime.UTC)
LATER = NOW + datetime.timedelta(hours=48)
LOCAL, INTL = Side.LOCAL.value, Side.INTERNATIONAL.value
BOTH = frozenset({LOCAL, INTL})
REGULAR, INTERNATIONAL = ApprovalMode.REGULAR.value, ApprovalMode.INTERNATIONAL.value


def junior_exec(tournament):
    """An accepted volunteer of ``tournament`` in its junior execs group, who holds no role."""
    user = make_caller("junior_exec", tournament)
    PersonFactory(tournament=tournament, user=user, email=user.email, status=S.APPROVED)
    return user


def _person(status=S.APPLIED, held="", vetoed="", hold_until=None):
    return SimpleNamespace(status=status, held_side=held, vetoed_side=vetoed, hold_until=hold_until)


def _plan(person, action, mode=REGULAR, sides=frozenset({LOCAL}), **kwargs):
    return plan(person, action, mode=mode, sides=sides, now=NOW, hold_hours=48, **kwargs)


def _held():
    return _person(S.HELD, held=LOCAL, hold_until=LATER)


def test_regular_approval_accepts_a_waiting_application():
    move = _plan(_person(), A.APPROVE)
    assert (move.status, move.held_side, move.hold_until) == (S.APPROVED, "", None)
    assert (move.action, move.side) == (A.APPROVE, "")


def test_international_approval_holds_it_for_the_other_side():
    move = _plan(_person(), A.APPROVE, mode=INTERNATIONAL, sides=frozenset({INTL}))
    assert (move.status, move.held_side, move.hold_until) == (S.HELD, INTL, LATER)
    assert (move.action, move.side) == (A.APPROVE, INTL)


def test_someone_holding_both_sides_holds_it_for_the_local_side():
    move = _plan(_person(), A.APPROVE, mode=INTERNATIONAL, sides=BOTH)
    assert (move.status, move.held_side) == (S.HELD, LOCAL)


def test_someone_who_holds_no_side_decides_nothing():
    for mode in (REGULAR, INTERNATIONAL):
        for action in (A.APPROVE, A.VETO, A.LIFT_VETO):
            with pytest.raises(Refused, match="Only the approvers"):
                _plan(_person(), action, mode=mode, sides=frozenset())


def test_the_other_side_confirms_a_hold():
    move = _plan(_held(), A.APPROVE, mode=INTERNATIONAL, sides=frozenset({INTL}))
    assert (move.status, move.action, move.side) == (S.APPROVED, A.CONFIRM, INTL)
    assert (move.held_side, move.hold_until) == ("", None)


def test_the_side_that_held_it_cannot_confirm_it():
    with pytest.raises(Refused, match="other side"):
        _plan(_held(), A.APPROVE, mode=INTERNATIONAL, sides=frozenset({LOCAL}))


def test_the_volunteer_who_held_it_cannot_confirm_it_even_holding_both_sides():
    with pytest.raises(Refused, match="cannot confirm"):
        _plan(_held(), A.APPROVE, mode=INTERNATIONAL, sides=BOTH, same_user=True)
    # Another volunteer holding both sides confirms it, for the side that has not approved.
    move = _plan(_held(), A.APPROVE, mode=INTERNATIONAL, sides=BOTH)
    assert (move.status, move.action, move.side) == (S.APPROVED, A.CONFIRM, INTL)


def test_a_hold_left_from_international_mode_is_accepted_by_one_regular_approval():
    move = _plan(_held(), A.APPROVE, mode=REGULAR)
    assert (move.status, move.action) == (S.APPROVED, A.CONFIRM)


def test_a_hold_accepts_once_it_runs_out_and_not_before():
    expired = _person(S.HELD, held=LOCAL, hold_until=NOW)
    move = plan(expired, A.HOLD_EXPIRED, mode=INTERNATIONAL, now=NOW, hold_hours=48)
    assert (move.status, move.held_side, move.hold_until) == (S.APPROVED, "", None)
    for person in (_held(), _person()):
        with pytest.raises(Refused, match="not run out"):
            plan(person, A.HOLD_EXPIRED, mode=INTERNATIONAL, now=NOW, hold_hours=48)


def test_a_regular_veto_rejects_with_no_side():
    move = _plan(_person(), A.VETO)
    assert (move.status, move.vetoed_side, move.hold_until) == (S.DECLINED, "", None)


def test_an_international_veto_records_the_vetoing_side():
    move = _plan(_person(), A.VETO, mode=INTERNATIONAL, sides=frozenset({INTL}))
    assert (move.status, move.held_side, move.vetoed_side) == (S.DECLINED, "", INTL)


def test_a_veto_on_a_held_application_keeps_which_side_held_it():
    move = _plan(_held(), A.VETO, mode=INTERNATIONAL, sides=frozenset({INTL}))
    assert (move.status, move.held_side, move.vetoed_side) == (S.DECLINED, LOCAL, INTL)
    # The side that approved it may still veto it.
    move = _plan(_held(), A.VETO, mode=INTERNATIONAL, sides=frozenset({LOCAL}))
    assert (move.status, move.vetoed_side) == (S.DECLINED, LOCAL)


def test_a_hold_that_has_run_out_takes_no_veto():
    # Accepted once the hold check runs (``expire_holds``), which may come minutes later.
    intl = frozenset({INTL})
    for until in (NOW, NOW - datetime.timedelta(minutes=1)):
        expired = _person(S.HELD, held=LOCAL, hold_until=until)
        with pytest.raises(Refused, match="hold has run out"):
            _plan(expired, A.VETO, mode=INTERNATIONAL, sides=intl, runs_out=lambda: True)
        # One the hold check leaves Held can only be rejected by a veto.
        move = _plan(expired, A.VETO, mode=INTERNATIONAL, sides=intl, runs_out=lambda: False)
        assert move.status == S.DECLINED
        move = _plan(expired, A.APPROVE, mode=INTERNATIONAL, sides=intl, runs_out=lambda: False)
        assert move.action == A.CONFIRM


def test_a_decided_application_takes_no_further_approval_or_veto():
    for status in (S.DECLINED, S.APPROVED):
        for action in (A.APPROVE, A.VETO):
            with pytest.raises(Refused, match="already decided"):
                _plan(_person(status), action)


def test_only_the_side_that_vetoed_lifts_the_veto():
    declined = _person(S.DECLINED, vetoed=INTL)
    with pytest.raises(Refused, match="side that vetoed"):
        _plan(declined, A.LIFT_VETO, mode=INTERNATIONAL, sides=frozenset({LOCAL}))
    move = _plan(declined, A.LIFT_VETO, mode=INTERNATIONAL, sides=frozenset({INTL}))
    assert (move.status, move.vetoed_side, move.hold_until) == (S.APPLIED, "", None)


def test_any_approver_lifts_a_regular_veto():
    move = _plan(_person(S.DECLINED), A.LIFT_VETO, sides=frozenset({INTL}))
    assert move.status == S.APPLIED


def test_lifting_a_veto_on_a_held_application_holds_it_again_with_a_fresh_hold():
    declined = _person(S.DECLINED, held=LOCAL, vetoed=INTL)
    move = _plan(declined, A.LIFT_VETO, mode=INTERNATIONAL, sides=frozenset({INTL}))
    assert (move.status, move.held_side, move.vetoed_side) == (S.HELD, LOCAL, "")
    assert move.hold_until == LATER


def test_only_a_rejected_application_has_a_veto_to_lift():
    for person in (_person(), _held(), _person(S.APPROVED)):
        with pytest.raises(Refused, match="Only a declined"):
            _plan(person, A.LIFT_VETO, mode=INTERNATIONAL)


def test_a_peer_only_approves_a_waiting_application_in_either_mode():
    for mode in (REGULAR, INTERNATIONAL):
        move = plan(_person(), A.PEER_APPROVE, mode=mode, peer=True, now=NOW, hold_hours=48)
        assert (move.status, move.action, move.held_side) == (S.APPROVED, A.PEER_APPROVE, "")
        refused = [
            (_person(), A.VETO),
            (_held(), A.PEER_APPROVE),
            (_person(S.DECLINED), A.LIFT_VETO),
            (_person(S.DECLINED), A.PEER_APPROVE),
        ]
        for person, action in refused:
            with pytest.raises(Refused, match="only approve"):
                plan(person, action, mode=mode, peer=True, now=NOW, hold_hours=48)


def test_an_approver_cannot_take_the_peer_step():
    with pytest.raises(Refused, match="Only the approvers"):
        _plan(_person(), A.PEER_APPROVE)


@pytest.mark.django_db
class TestRecord:
    def test_a_recorded_move_is_saved_and_logged(self, tournament, host):
        person = make_applicant(tournament=tournament)
        decision = record(person, _plan(person, A.APPROVE, mode=INTERNATIONAL), actor=host)
        person.refresh_from_db()
        assert (person.status, person.held_side, person.hold_until) == (S.HELD, LOCAL, LATER)
        assert (decision.person, decision.actor) == (person, host)
        assert (decision.action, decision.side, decision.notice_state) == (A.APPROVE, LOCAL, "")
        assert held_by(person) == host.pk

    def test_of_two_people_deciding_at_once_only_one_succeeds(self, tournament, host):
        person = make_applicant(tournament=tournament)
        first, second = Person.objects.get(pk=person.pk), Person.objects.get(pk=person.pk)
        approve, veto = _plan(first, A.APPROVE), _plan(second, A.VETO)
        record(first, approve, actor=host)
        with pytest.raises(Refused, match="in the meantime"):
            record(second, veto, actor=UserFactory())
        person.refresh_from_db()
        assert person.status == S.APPROVED
        assert [d.action for d in person.application_decisions.all()] == [A.APPROVE]

    def test_a_veto_leaves_a_rejection_notice_that_a_lifted_veto_cancels(self, tournament, host):
        person = make_applicant(tournament=tournament)
        veto = record(person, _plan(person, A.VETO), actor=host)
        assert veto.notice_state == Notice.PENDING
        lifted = record(person, _plan(person, A.LIFT_VETO), actor=host)
        veto.refresh_from_db()
        person.refresh_from_db()
        assert (veto.notice_state, lifted.notice_state) == (Notice.CANCELLED, "")
        assert (person.status, person.vetoed_side) == (S.APPLIED, "")

    def test_accepting_a_rejected_person_by_hand_clears_the_veto_and_its_notice(
        self, tournament, host
    ):
        person = make_applicant(tournament=tournament)
        veto = record(
            person, _plan(person, A.VETO, mode=INTERNATIONAL, sides=frozenset({INTL})), actor=host
        )
        set_status(person, S.APPROVED, by=host)
        veto.refresh_from_db()
        person.refresh_from_db()
        assert (person.status, person.vetoed_side, person.held_side) == (S.APPROVED, "", "")
        assert veto.notice_state == Notice.CANCELLED


@pytest.mark.django_db
class TestSides:
    def test_who_holds_which_side_of_an_application(self, tournament, host):
        applicant = make_applicant(tournament=tournament)  # offers to referee: a soccer one
        soccer = make_caller("soccer.committee", tournament)
        rescue = make_caller("rescue.committee", tournament)
        member = group_member(tournament, INTL)

        def sides(user):
            return approver_sides(user, tournament, staff_snapshot(user, tournament), applicant)

        assert sides(host) == {LOCAL}
        assert sides(soccer) == {INTL}
        assert sides(rescue) == frozenset()  # not their sport
        assert sides(member) == {INTL}  # a group approves any applicant
        assert sides(applicant.user) == frozenset()

    @pytest.mark.parametrize("mode, expected", [(REGULAR, frozenset()), (INTERNATIONAL, {INTL})])
    def test_a_junior_exec_approves_for_the_international_side_in_international_mode(
        self, tournament, mode, expected
    ):
        tournament.approval_mode = mode
        tournament.save(update_fields=["approval_mode"])
        junior_exec = make_caller("junior_exec", tournament)
        applicant = make_applicant(tournament=tournament)
        staff = staff_snapshot(junior_exec, tournament)
        assert approver_sides(junior_exec, tournament, staff, applicant) == expected

    def test_nobody_holds_a_side_on_their_own_application(self, tournament):
        member = group_member(tournament, LOCAL)
        own = make_applicant(tournament=TournamentlessUser.tournament(tournament), user=member)
        assert approver_sides(member, own.tournament, staff_snapshot(member, tournament), own) == (
            frozenset()
        )


class TournamentlessUser:
    """``make_applicant`` for a user who already is a person elsewhere needs its own tournament
    row only in name: the side rule looks at the applicant's account, not at the tournament."""

    @staticmethod
    def tournament(tournament):
        from core.tests.factories import TournamentFactory

        return TournamentFactory(region=tournament.region)


def _decide_url(tournament, person):
    return reverse(
        "tournament:application_decide", kwargs={"slug": tournament.slug, "pk": person.pk}
    )


def _decide(client, tournament, person, decision, **data):
    """``decision`` posted from a page loaded now (:func:`tests.helpers.decide_data`)."""
    return client.post(_decide_url(tournament, person), decide_data(person, decision, **data))


def _dashboard(client, tournament):
    return client.get(reverse("tournament:dashboard", kwargs={"slug": tournament.slug}))


def _waiting(client, tournament):
    return client.get(reverse("tournament:applications", kwargs={"slug": tournament.slug}))


def _groups(client, tournament, **data):
    """An organizer's change to the approval groups, from the Settings tab."""
    url = reverse("tournament:applications_groups", kwargs={"slug": tournament.slug})
    return client.post(url, data)


def _peers_on(tournament):
    tournament.volunteers_may_decide_requests = True
    tournament.save(update_fields=["volunteers_may_decide_requests"])


def _said(response) -> str:
    return " ".join(str(message) for message in get_messages(response.wsgi_request))


CHANGED = "changed while your page was open, so nothing was done"
RIGHTS = "What you may do with the application from"  # their groups, roles or peer switch
OFFER = "is no longer one you can give"


def _client(user):
    client = Client()
    client.force_login(user)
    return client


def _mails(tournament, purpose):
    rows = OutboundEmail.objects.filter(tournament=tournament).order_by("id")
    return [row for row in rows if purpose in row.types]


@pytest.mark.django_db
class TestInternationalDecisions:
    @pytest.fixture(autouse=True)
    def _international(self, tournament):
        tournament.approval_mode = ApprovalMode.INTERNATIONAL
        tournament.save(update_fields=["approval_mode"])

    def test_one_side_holds_and_the_other_confirms(self, host_client, tournament):
        committee = make_caller("soccer.committee", tournament)
        person = make_applicant(tournament=tournament)

        _decide(host_client, tournament, person, "hold")
        person.refresh_from_db()
        assert (person.status, person.held_side) == (S.HELD, LOCAL)
        # Held is not yet a volunteer: no role, no mail to them; the other side is told.
        assert not RoleAssignment.objects.filter(person=person).exists()
        assert not OutboundEmail.objects.filter(to_email=person.email).exists()
        waiting = _mails(tournament, Purpose.APPROVAL_WAITING)
        assert [mail.to_email for mail in waiting] == [committee.email]

        _decide(_client(committee), tournament, person, "confirm")
        person.refresh_from_db()
        assert (person.status, person.held_side, person.hold_until) == (S.APPROVED, "", None)
        steps = person.application_decisions.order_by("id").values_list("action", "side")
        assert list(steps) == [(A.APPROVE, LOCAL), (A.CONFIRM, INTL)]
        assert OutboundEmail.objects.filter(to_email=person.email).count() == 1

    def _ran_out(self, host_client, tournament, person, helper):
        """``person`` held by the host with ``helper`` picked, the hold ended a minute ago."""
        _decide(host_client, tournament, person, "hold", roles_shown="1", roles=[helper.pk])
        person.refresh_from_db()
        person.hold_until = timezone.now() - datetime.timedelta(minutes=1)
        person.save(update_fields=["hold_until"])

    @pytest.mark.parametrize("decision", ["decline", "confirm"])
    def test_a_late_decision_preserves_the_held_roles(self, host_client, tournament, decision):
        committee = make_caller("soccer.committee", tournament)
        person = make_applicant(tournament=tournament)
        helper = RoleFactory(tournament=tournament)
        self._ran_out(host_client, tournament, person, helper)
        person.refresh_from_db()

        response = _decide(_client(committee), tournament, person, decision, roles_shown="1")
        assert "hold has run out" in _said(response)
        person.refresh_from_db()
        assert (person.status, person.held_side) == (S.HELD, LOCAL)
        assert [d.roles for d in person.application_decisions.all()] == [[helper.pk]]

    @pytest.mark.parametrize("stuck", ["no approve step", "roles deleted", "deactivated"])
    def test_a_hold_the_hold_check_leaves_held_still_takes_a_veto_after_it_ran_out(
        self, host_client, tournament, stuck
    ):
        # ``expire_holds`` never accepts these, so a veto is the only way to reject them.
        committee = make_caller("soccer.committee", tournament)
        person = make_applicant(tournament=tournament)
        helper = RoleFactory(tournament=tournament)
        self._ran_out(host_client, tournament, person, helper)
        if stuck == "no approve step":
            person.application_decisions.filter(action=A.APPROVE).delete()
        elif stuck == "roles deleted":
            helper.delete()
        else:
            person.user.is_active = False
            person.user.save(update_fields=["is_active"])
        person.refresh_from_db()

        response = _decide(_client(committee), tournament, person, "decline")
        assert "hold has run out" not in _said(response)
        person.refresh_from_db()
        assert person.status == S.DECLINED
        assert person.application_decisions.filter(action=A.VETO).exists()

    def test_a_confirmer_keeps_the_roles_of_the_hold_though_she_cannot_give_them(
        self, host, host_client, tournament
    ):
        helper = RoleFactory(tournament=tournament, name="Helper")
        mia = junior_exec(tournament)  # gives no role herself
        person = make_applicant(tournament=tournament)
        _decide(host_client, tournament, person, "hold", roles_shown="1", roles=[helper.pk])
        person.refresh_from_db()

        [row] = add_role_picks(mia, tournament, [person], {person.pk: GROUP})
        # The hold's role is ticked; her group is offered the applicant's wishes too, unticked.
        assert [tick.key for tick in row.role_picks if tick.checked] == [str(helper.pk)]
        _decide(_client(mia), tournament, person, "confirm", roles_shown="1", roles=[helper.pk])
        person.refresh_from_db()
        assert person.status == S.APPROVED
        # Given as the approver's who picked it.
        grants = RoleAssignment.objects.filter(person=person).values_list("role", "granted_by")
        assert list(grants) == [(helper.pk, host.pk)]

    def test_a_confirmation_gives_no_role_outside_its_offer(self, host_client, tournament):
        helper = RoleFactory(tournament=tournament, name="Helper")
        forged = RoleFactory(tournament=tournament, name="Gate")
        person = make_applicant(tournament=tournament)
        _decide(host_client, tournament, person, "hold", roles_shown="1", roles=[helper.pk])

        client = _client(junior_exec(tournament))
        said = _said(
            _decide(
                client, tournament, person, "confirm", roles_shown="1", roles=[helper.pk, forged.pk]
            )
        )
        assert OFFER in said
        person.refresh_from_db()
        assert person.status == S.HELD
        assert not RoleAssignment.objects.filter(person=person).exists()

    def test_two_organizers_cannot_hold_and_confirm_between_them(self, host_client, tournament):
        person = make_applicant(tournament=tournament)
        _decide(host_client, tournament, person, "hold")
        for organizer in (None, make_caller("host", tournament)):
            client = host_client if organizer is None else _client(organizer)
            _decide(client, tournament, person, "confirm")
            person.refresh_from_db()
            assert person.status == S.HELD
        assert person.application_decisions.count() == 1

    def test_a_start_hold_dialog_left_open_cannot_confirm_a_hold_started_meanwhile(
        self, host_client, tournament
    ):
        # Two approvers open the same Waiting application; the organizer starts the hold first.
        helper = RoleFactory(tournament=tournament, name="Helper")
        committee = _client(make_caller("soccer.committee", tournament))
        person = make_applicant(tournament=tournament)
        url = _decide_url(tournament, person)
        page = _dashboard(committee, tournament).content.decode()
        assert "Approve and start hold" in page
        _decide(host_client, tournament, person, "hold", roles_shown="1", roles=[helper.pk])

        assert CHANGED in _said(committee.post(url, submitted(page, url, "hold")))
        person.refresh_from_db()
        assert (person.status, person.held_side) == (S.HELD, LOCAL)
        assert [(d.action, d.roles) for d in person.application_decisions.all()] == [
            (A.APPROVE, [helper.pk])
        ]
        assert not RoleAssignment.objects.filter(person=person).exists()
        assert not OutboundEmail.objects.filter(to_email=person.email).exists()

    def test_a_junior_exec_page_from_before_a_hold_cannot_accept_without_its_roles(
        self, host_client, tournament
    ):
        # Mira waits. A junior exec has the dashboard open while the organizer starts a hold
        # with roles; then she posts the approval her page offered (it showed her no role).
        roles = [RoleFactory(tournament=tournament, name=f"Role {n}").pk for n in range(3)]
        mia = _client(junior_exec(tournament))
        person = make_applicant(tournament=tournament, first_name="Mira")
        url = _decide_url(tournament, person)
        page = _dashboard(mia, tournament).content.decode()
        _decide(host_client, tournament, person, "hold", roles_shown="1", roles=roles)

        stale = {**submitted(page, url, "decline"), "decision": "hold", "roles_shown": "1"}
        assert CHANGED in _said(mia.post(url, stale))
        person.refresh_from_db()
        assert person.status == S.HELD
        assert [d.roles for d in person.application_decisions.all()] == [roles]
        assert not RoleAssignment.objects.filter(person=person).exists()
        assert not OutboundEmail.objects.filter(to_email=person.email).exists()

    def test_a_stale_start_hold_dialog_says_nothing_was_done_and_the_reload_confirms(
        self, host_client, tournament
    ):
        helper = RoleFactory(tournament=tournament, name="Helper")
        committee = _client(make_caller("soccer.committee", tournament))
        person = make_applicant(tournament=tournament)
        url = _decide_url(tournament, person)
        page = _dashboard(committee, tournament).content.decode()
        _decide(host_client, tournament, person, "hold", roles_shown="1", roles=[helper.pk])

        said = _said(committee.post(url, submitted(page, url, "hold")))
        assert CHANGED in said and "Accepted" not in said and "Approved" not in said
        # Looked at again, the page names the step that is open now: confirming the hold.
        page = _dashboard(committee, tournament).content.decode()
        assert "Confirm now" in page and "Approve and start hold" not in page
        committee.post(url, submitted(page, url, "confirm"))
        person.refresh_from_db()
        assert person.status == S.APPROVED
        given = RoleAssignment.objects.filter(person=person).values_list("role", flat=True)
        assert list(given) == [helper.pk]

    def test_a_start_hold_dialog_does_not_accept_once_its_approver_is_only_a_peer(
        self, host_client, tournament
    ):
        # She approves for the international side by her group, and holds a Soccer role: out
        # of the group, she accepts a Soccer applicant at once as a peer, with no hold.
        _peers_on(tournament)
        user = make_caller("soccer.inspector", tournament)
        group = ApprovalGroup.objects.create(tournament=tournament, name="Abroad", side=INTL)
        member = ApprovalGroupMember.objects.create(group=group, user=user)
        client = _client(user)
        person = make_applicant(tournament=tournament)
        url = _decide_url(tournament, person)
        page = _dashboard(client, tournament).content.decode()
        assert "Approve and start hold" in page
        _groups(host_client, tournament, action="remove", member=member.pk)
        assert not ApprovalGroupMember.objects.exists()

        assert RIGHTS in _said(client.post(url, submitted(page, url, "hold")))
        person.refresh_from_db()
        assert person.status == S.APPLIED
        assert not person.application_decisions.exists()
        assert not RoleAssignment.objects.filter(person=person).exists()

    def test_a_peers_approval_does_not_start_a_hold_once_she_joined_a_group(
        self, host_client, tournament
    ):
        _peers_on(tournament)
        user = make_caller("soccer.inspector", tournament)
        client = _client(user)
        person = make_applicant(tournament=tournament)
        url = _decide_url(tournament, person)
        page = _dashboard(client, tournament).content.decode()
        group = ApprovalGroup.objects.create(tournament=tournament, name="Abroad", side=INTL)
        _groups(host_client, tournament, action="add", group=group.pk, email=user.email)
        assert ApprovalGroupMember.objects.filter(user=user).exists()

        assert RIGHTS in _said(client.post(url, submitted(page, url, "approve")))
        person.refresh_from_db()
        assert person.status == S.APPLIED
        assert not person.application_decisions.exists()

    def test_a_confirm_dialog_from_before_the_application_was_sent_again_does_nothing(
        self, host_client, tournament
    ):
        helper = RoleFactory(tournament=tournament, name="Helper")
        member = _client(group_member(tournament, INTL))
        person = make_applicant(tournament=tournament)
        url = _decide_url(tournament, person)
        _decide(host_client, tournament, person, "hold", roles_shown="1", roles=[helper.pk])
        page = _dashboard(member, tournament).content.decode()
        assert "Confirm now" in page
        # Held, she sends it again with another wish: the hold stays, and so does its end.
        gate = RoleFactory(tournament=tournament, name="Gate")
        record_application(tournament, person.user, first_name="Ada", last_name="L", wishes=[gate])
        person.refresh_from_db()
        assert person.status == S.HELD

        assert CHANGED in _said(member.post(url, submitted(page, url, "confirm")))
        person.refresh_from_db()
        assert person.status == S.HELD
        assert not RoleAssignment.objects.filter(person=person).exists()

    def test_a_start_hold_dialog_from_before_the_mode_changed_does_not_accept(
        self, host_client, tournament
    ):
        committee = _client(make_caller("soccer.committee", tournament))
        person = make_applicant(tournament=tournament)
        url = _decide_url(tournament, person)
        page = _dashboard(committee, tournament).content.decode()
        kwargs = {"slug": tournament.slug}
        settings = host_client.get(reverse("tournament:applications_settings", kwargs=kwargs))
        rules = reverse("tournament:applications_rules", kwargs=kwargs)
        host_client.post(rules, {**shown_rules(settings), "approval_mode": REGULAR})
        tournament.refresh_from_db()
        assert tournament.approval_mode == REGULAR

        assert CHANGED in _said(committee.post(url, submitted(page, url, "hold")))
        person.refresh_from_db()
        assert person.status == S.APPLIED

    def test_a_junior_exec_who_gives_no_role_gets_a_note_instead_of_an_empty_hold_dialog(
        self, host_client, tournament
    ):
        helper = RoleFactory(tournament=tournament, name="Helper")
        mia = _client(junior_exec(tournament))
        # No wish either: her group would be offered a wished role.
        person = make_applicant(tournament=tournament, referee=False)
        url = _decide_url(tournament, person)
        page = _dashboard(mia, tournament).content.decode()
        assert f'id="accept-{person.pk}"' not in page and "Approve and start hold" not in page
        assert "you cannot start the hold" in page
        assert submitted(page, url, "decline")  # she may still veto

        # Once the other side holds it, she confirms it with the hold's roles.
        _decide(host_client, tournament, person, "hold", roles_shown="1", roles=[helper.pk])
        page = _dashboard(mia, tournament).content.decode()
        assert "Confirm now" in page
        mia.post(url, submitted(page, url, "confirm"))
        person.refresh_from_db()
        assert person.status == S.APPROVED

    def test_a_decision_that_does_not_say_what_its_page_showed_is_refused(
        self, host_client, tournament
    ):
        person = make_applicant(tournament=tournament)
        response = host_client.post(_decide_url(tournament, person), {"decision": "approve"})
        assert CHANGED in _said(response)
        person.refresh_from_db()
        assert person.status == S.APPLIED

    def test_whoever_approved_cannot_confirm_through_a_group_of_the_other_side(
        self, host, host_client, tournament
    ):
        group = ApprovalGroup.objects.create(tournament=tournament, name="Abroad", side=INTL)
        ApprovalGroupMember.objects.create(group=group, user=host)
        person = make_applicant(tournament=tournament)
        _decide(host_client, tournament, person, "hold")
        _decide(host_client, tournament, person, "confirm")
        person.refresh_from_db()
        assert person.status == S.HELD
        # Another member of that group is the other side, and confirms.
        _decide(_client(group_member(tournament, INTL)), tournament, person, "confirm")
        person.refresh_from_db()
        assert person.status == S.APPROVED

    def test_a_veto_is_lifted_only_by_the_side_that_vetoed(self, host_client, tournament):
        committee = _client(make_caller("soccer.committee", tournament))
        person = make_applicant(tournament=tournament)
        _decide(host_client, tournament, person, "decline")
        person.refresh_from_db()
        assert (person.status, person.vetoed_side) == (S.DECLINED, LOCAL)
        assert not OutboundEmail.objects.filter(to_email=person.email).exists()

        _decide(committee, tournament, person, "lift")
        person.refresh_from_db()
        assert person.status == S.DECLINED

        _decide(host_client, tournament, person, "lift")
        person.refresh_from_db()
        assert (person.status, person.vetoed_side) == (S.APPLIED, "")
        steps = person.application_decisions.order_by("id").values_list("action", flat=True)
        assert list(steps) == [A.VETO, A.LIFT_VETO]

    def test_a_group_member_lifts_from_the_dashboard_only_a_veto_of_their_side(
        self, host_client, tournament
    ):
        committee = _client(make_caller("soccer.committee", tournament))
        ours, theirs = make_applicant(tournament=tournament), make_applicant(tournament=tournament)
        _decide(host_client, tournament, ours, "decline")  # the local side's veto
        _decide(committee, tournament, theirs, "decline")  # the international side's
        member = _client(group_member(tournament, LOCAL))
        dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        assert member.get(dashboard).context["liftable_vetoes"] == [ours]

        _decide(member, tournament, theirs, "lift")
        _decide(member, tournament, ours, "lift")
        ours.refresh_from_db()
        theirs.refresh_from_db()
        assert (ours.status, theirs.status) == (S.APPLIED, S.DECLINED)
        assert member.get(dashboard).context["liftable_vetoes"] == []

    def test_a_peer_accepts_a_waiting_application_and_does_nothing_else(self, tournament):
        tournament.volunteers_may_decide_requests = True
        tournament.save(update_fields=["volunteers_may_decide_requests"])
        peer = _client(make_caller("soccer.inspector", tournament))
        person = make_applicant(tournament=tournament)

        _decide(peer, tournament, person, "decline")
        person.refresh_from_db()
        assert person.status == S.APPLIED

        _decide(peer, tournament, person, "approve")
        person.refresh_from_db()
        assert person.status == S.APPROVED  # no hold: a peer's approval accepts
        assert [d.action for d in person.application_decisions.all()] == [A.PEER_APPROVE]

    def test_peers_decide_only_from_the_set_date(self, tournament):
        today = timezone.localdate(timezone=tournament_tz(tournament))
        tournament.volunteers_may_decide_requests = True
        tournament.peer_approval_from = today + datetime.timedelta(days=1)
        tournament.save(update_fields=["volunteers_may_decide_requests", "peer_approval_from"])
        peer = _client(make_caller("soccer.inspector", tournament))
        person = make_applicant(tournament=tournament)

        _decide(peer, tournament, person, "approve")
        person.refresh_from_db()
        assert person.status == S.APPLIED

        tournament.peer_approval_from = today
        tournament.save(update_fields=["peer_approval_from"])
        _decide(peer, tournament, person, "approve")
        person.refresh_from_db()
        assert person.status == S.APPROVED


@pytest.mark.django_db
class TestRegularDecisions:
    def test_one_approval_accepts_and_a_second_changes_nothing(self, host_client, tournament):
        person = make_applicant(tournament=tournament)
        url = _decide_url(tournament, person)
        body = decide_data(person, "approve")
        host_client.post(url, body)
        _decide(_client(make_caller("soccer.committee", tournament)), tournament, person, "decline")
        # A double click posts the same form again: refused, it gives nothing twice.
        assert CHANGED in _said(host_client.post(url, body))
        person.refresh_from_db()
        assert person.status == S.APPROVED
        assert [d.action for d in person.application_decisions.all()] == [A.APPROVE]
        assert Referee.objects.filter(person=person).count() == 1
        # One mail: the roles text, as the approval gives the tournament's default roles.
        (sent,) = OutboundEmail.objects.filter(to_email=person.email)
        assert Purpose.ROLE_ASSIGNED in sent.types
        assert PendingToast.objects.filter(recipient=person.user).count() == 1

    def test_an_accept_dialog_from_before_the_application_was_sent_again_does_nothing(
        self, host_client, tournament
    ):
        person = make_applicant(tournament=tournament)
        url = _decide_url(tournament, person)
        page = _waiting(host_client, tournament).content.decode()
        helper = RoleFactory(tournament=tournament, name="Helper")
        record_application(
            tournament, person.user, first_name="Ada", last_name="L", wishes=[helper]
        )

        assert CHANGED in _said(host_client.post(url, submitted(page, url, "approve")))
        person.refresh_from_db()
        assert person.status == S.APPLIED
        assert not person.application_decisions.exists()

    def test_an_accept_dialog_gives_nothing_when_a_role_it_ticked_is_gone(
        self, host_client, tournament
    ):
        helper = RoleFactory(tournament=tournament, name="Helper")
        gate = RoleFactory(tournament=tournament, name="Gate")
        person = make_applicant(tournament=tournament)
        url = _decide_url(tournament, person)
        page = _waiting(host_client, tournament).content.decode()
        ticked = {**submitted(page, url, "approve"), "roles": [helper.pk, gate.pk]}
        gate.delete()  # another organizer deletes it while the dialog is open

        assert OFFER in _said(host_client.post(url, ticked))
        person.refresh_from_db()
        assert person.status == S.APPLIED
        assert not RoleAssignment.objects.filter(person=person).exists()

    def test_a_group_member_decides_an_applicant_of_any_league(self, tournament):
        person = make_applicant(tournament=tournament)
        _decide(_client(group_member(tournament, LOCAL)), tournament, person, "decline")
        person.refresh_from_db()
        assert person.status == S.DECLINED

    def test_a_veto_with_no_page_to_return_to_ends_where_the_member_may_look(self, tournament):
        """A group member sees no Volunteer applications: a veto posted without ``next`` goes
        on to the rejection e-mail and, once it is skipped, to the dashboard."""
        member = _client(group_member(tournament, LOCAL))
        person = make_applicant(tournament=tournament)
        editor = _decide(member, tournament, person, "decline")["Location"]
        page = member.get(editor)
        back = page.context["back"]
        done = member.post(
            editor, {"action": "skip", "next": back, "notice": page.context["notice"].pk}
        )
        dashboard = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        assert (back, done["Location"]) == (dashboard, dashboard)
        assert member.get(dashboard).status_code == 200


@pytest.mark.django_db
class TestResubmission:
    def _apply_again(self, tournament, person):
        record_application(
            tournament,
            person.user,
            first_name="Ada",
            last_name="Lovelace",
            wishes=[RoleFactory(tournament=tournament, name="Helper")],
        )

    def test_a_held_application_keeps_its_hold_when_it_is_sent_again(self, tournament):
        person = make_applicant(
            tournament=tournament, status=S.HELD, held_side=LOCAL, hold_until=LATER, decided_at=NOW
        )
        applied_at = person.applied_at
        self._apply_again(tournament, person)
        person.refresh_from_db()
        assert (person.status, person.held_side, person.hold_until) == (S.HELD, LOCAL, LATER)
        assert (person.decided_at, person.applied_at) == (NOW, applied_at)

    def test_a_rejected_person_cannot_apply_again(self, tournament):
        person = make_applicant(tournament=tournament, status=S.DECLINED, last_name="Before")
        with pytest.raises(Rejected):
            self._apply_again(tournament, person)
        person.refresh_from_db()
        assert (person.status, person.last_name) == (S.DECLINED, "Before")
