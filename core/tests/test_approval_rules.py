"""The application transition table (``core.people.approval``) in both approval modes, who holds
which side (``core.people.approvers``), and the decide view on top of them."""

import datetime
from types import SimpleNamespace

import pytest
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.mail.models import OutboundEmail
from core.models import RoleAssignment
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
from core.people.models import Person
from core.people.service import set_status
from core.tests.factories import (
    PersonFactory,
    RoleFactory,
    UserFactory,
    group_member,
    make_applicant,
)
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


@pytest.mark.django_db
def test_a_recorded_move_is_saved_logged_and_settles_races_and_notices(tournament, host):
    person = make_applicant(tournament=tournament)
    decision = record(person, _plan(person, A.APPROVE, mode=INTERNATIONAL), actor=host)
    person.refresh_from_db()
    assert (person.status, person.held_side, person.hold_until) == (S.HELD, LOCAL, LATER)
    assert (decision.person, decision.actor) == (person, host)
    assert (decision.action, decision.side, decision.notice_state) == (A.APPROVE, LOCAL, "")
    assert held_by(person) == host.pk

    # Of two people deciding at once only one succeeds.
    person = make_applicant(tournament=tournament)
    first, second = Person.objects.get(pk=person.pk), Person.objects.get(pk=person.pk)
    approve, veto = _plan(first, A.APPROVE), _plan(second, A.VETO)
    record(first, approve, actor=host)
    with pytest.raises(Refused, match="in the meantime"):
        record(second, veto, actor=UserFactory())
    person.refresh_from_db()
    assert person.status == S.APPROVED
    assert [d.action for d in person.application_decisions.all()] == [A.APPROVE]

    # A veto leaves a rejection notice that a lifted veto cancels.
    person = make_applicant(tournament=tournament)
    veto = record(person, _plan(person, A.VETO), actor=host)
    assert veto.notice_state == Notice.PENDING
    lifted = record(person, _plan(person, A.LIFT_VETO), actor=host)
    veto.refresh_from_db()
    person.refresh_from_db()
    assert (veto.notice_state, lifted.notice_state) == (Notice.CANCELLED, "")
    assert (person.status, person.vetoed_side) == (S.APPLIED, "")

    # Accepting a rejected person by hand clears the veto and its notice.
    person = make_applicant(tournament=tournament)
    veto = record(
        person, _plan(person, A.VETO, mode=INTERNATIONAL, sides=frozenset({INTL})), actor=host
    )
    set_status(person, S.APPROVED, by=host)
    veto.refresh_from_db()
    person.refresh_from_db()
    assert (person.status, person.vetoed_side, person.held_side) == (S.APPROVED, "", "")
    assert veto.notice_state == Notice.CANCELLED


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


def _groups(client, tournament, **data):
    """An organizer's change to the approval groups, from the Settings tab."""
    url = reverse("tournament:applications_groups", kwargs={"slug": tournament.slug})
    return client.post(url, data)


def _peers_on(tournament):
    tournament.volunteers_may_decide_requests = True
    tournament.save(update_fields=["volunteers_may_decide_requests"])


def _said(response) -> str:
    # Only what this response queued: messages an earlier one left unread stay out.
    return " ".join(str(message) for message in response.wsgi_request._messages._queued_messages)


CHANGED = "changed while your page was open, so nothing was done"
RIGHTS = "What you may do with the application from"  # their groups, roles or peer switch
OFFER = "is no longer one you can give"


def _client(user):
    client = Client()
    client.force_login(user)
    return client


@pytest.fixture
def international(tournament):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])


@pytest.mark.django_db
def test_a_confirmation_keeps_the_roles_of_the_hold_and_gives_none_outside_its_offer(
    host, host_client, tournament, international
):
    helper = RoleFactory(tournament=tournament, name="Helper")
    mia = junior_exec(tournament)  # gives no role herself
    person = make_applicant(tournament=tournament)
    _decide(host_client, tournament, person, "hold", roles_shown="1", roles=[helper.pk])
    person.refresh_from_db()

    # A role outside the offer is refused.
    forged = RoleFactory(tournament=tournament, name="Gate")
    said = _said(
        _decide(
            _client(mia),
            tournament,
            person,
            "confirm",
            roles_shown="1",
            roles=[helper.pk, forged.pk],
        )
    )
    assert OFFER in said
    person.refresh_from_db()
    assert person.status == S.HELD
    assert not RoleAssignment.objects.filter(person=person).exists()

    [row] = add_role_picks(mia, tournament, [person], {person.pk: GROUP})
    # The hold's role is ticked; her group is offered the applicant's wishes too, unticked.
    assert [tick.key for tick in row.role_picks if tick.checked] == [str(helper.pk)]
    _decide(_client(mia), tournament, person, "confirm", roles_shown="1", roles=[helper.pk])
    person.refresh_from_db()
    assert person.status == S.APPROVED
    # Given as the approver's who picked it.
    grants = RoleAssignment.objects.filter(person=person).values_list("role", "granted_by")
    assert list(grants) == [(helper.pk, host.pk)]


@pytest.mark.django_db
def test_a_dialog_left_open_does_nothing_once_the_application_changed(
    host_client, tournament, international
):
    helper = RoleFactory(tournament=tournament, name="Helper")
    committee = _client(make_caller("soccer.committee", tournament))

    # A start-hold dialog left open cannot confirm a hold started meanwhile; the reload names
    # the step that is open now (confirming the hold) and nothing was said to be accepted.
    person = make_applicant(tournament=tournament)
    url = _decide_url(tournament, person)
    page = _dashboard(committee, tournament).content.decode()
    assert "Approve and start hold" in page
    _decide(host_client, tournament, person, "hold", roles_shown="1", roles=[helper.pk])
    said = _said(committee.post(url, submitted(page, url, "hold")))
    assert CHANGED in said and "Accepted" not in said and "Approved" not in said
    person.refresh_from_db()
    assert (person.status, person.held_side) == (S.HELD, LOCAL)
    assert [(d.action, d.roles) for d in person.application_decisions.all()] == [
        (A.APPROVE, [helper.pk])
    ]
    assert not RoleAssignment.objects.filter(person=person).exists()
    assert not OutboundEmail.objects.filter(to_email=person.email).exists()
    page = _dashboard(committee, tournament).content.decode()
    assert "Confirm now" in page
    committee.post(url, submitted(page, url, "confirm"))
    person.refresh_from_db()
    assert person.status == S.APPROVED
    given = RoleAssignment.objects.filter(person=person).values_list("role", flat=True)
    assert list(given) == [helper.pk]

    # A junior exec's page from before a hold cannot accept without the hold's roles.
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

    # A decision that does not say what its page showed is refused.
    person = make_applicant(tournament=tournament)
    response = host_client.post(_decide_url(tournament, person), {"decision": "approve"})
    assert CHANGED in _said(response)
    person.refresh_from_db()
    assert person.status == S.APPLIED

    # A start-hold dialog does not accept once its approver is only a peer (out of her group,
    # she holds a Soccer role: she accepts a Soccer applicant at once as a peer, with no hold),
    # nor does a peer's approval start a hold once she joined a group.
    _peers_on(tournament)
    user = make_caller("soccer.inspector", tournament)
    group = ApprovalGroup.objects.create(tournament=tournament, name="Abroad", side=INTL)
    group_row = ApprovalGroupMember.objects.create(group=group, user=user)
    client = _client(user)
    person = make_applicant(tournament=tournament)
    url = _decide_url(tournament, person)
    page = _dashboard(client, tournament).content.decode()
    assert "Approve and start hold" in page
    _groups(host_client, tournament, action="remove", member=group_row.pk)
    assert not ApprovalGroupMember.objects.filter(pk=group_row.pk).exists()
    assert RIGHTS in _said(client.post(url, submitted(page, url, "hold")))
    person.refresh_from_db()
    assert person.status == S.APPLIED
    assert not person.application_decisions.exists()
    assert not RoleAssignment.objects.filter(person=person).exists()

    peer_person = make_applicant(tournament=tournament)
    url = _decide_url(tournament, peer_person)
    page = _dashboard(client, tournament).content.decode()
    _groups(host_client, tournament, action="add", group=group.pk, email=user.email)
    assert ApprovalGroupMember.objects.filter(user=user).exists()
    assert RIGHTS in _said(client.post(url, submitted(page, url, "approve")))
    peer_person.refresh_from_db()
    assert peer_person.status == S.APPLIED
    assert not peer_person.application_decisions.exists()

    # A start-hold dialog from before the mode changed does not accept.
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


@pytest.mark.django_db
def test_a_veto_is_lifted_only_by_the_side_that_vetoed(host_client, tournament, international):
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

    # A group member lifts from the dashboard only a veto of their side.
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


@pytest.mark.django_db
def test_a_peer_accepts_a_waiting_application_and_does_nothing_else(tournament, international):
    today = timezone.localdate(timezone=tournament_tz(tournament))
    tournament.volunteers_may_decide_requests = True
    tournament.peer_approval_from = today + datetime.timedelta(days=1)
    tournament.save(update_fields=["volunteers_may_decide_requests", "peer_approval_from"])
    peer = _client(make_caller("soccer.inspector", tournament))
    person = make_applicant(tournament=tournament)

    # Peers decide only from the set date.
    _decide(peer, tournament, person, "approve")
    person.refresh_from_db()
    assert person.status == S.APPLIED
    tournament.peer_approval_from = today
    tournament.save(update_fields=["peer_approval_from"])

    _decide(peer, tournament, person, "decline")
    person.refresh_from_db()
    assert person.status == S.APPLIED
    _decide(peer, tournament, person, "approve")
    person.refresh_from_db()
    assert person.status == S.APPROVED  # no hold: a peer's approval accepts
    assert [d.action for d in person.application_decisions.all()] == [A.PEER_APPROVE]


@pytest.mark.django_db
def test_an_application_sent_again(tournament):
    helper = RoleFactory(tournament=tournament, name="Helper")

    def apply_again(person):
        record_application(
            tournament, person.user, first_name="Ada", last_name="Lovelace", wishes=[helper]
        )

    # Recording it alone keeps the hold: the form ends it when something changed.
    person = make_applicant(
        tournament=tournament, status=S.HELD, held_side=LOCAL, hold_until=LATER, decided_at=NOW
    )
    applied_at = person.applied_at
    apply_again(person)
    person.refresh_from_db()
    assert (person.status, person.held_side, person.hold_until) == (S.HELD, LOCAL, LATER)
    assert (person.decided_at, person.applied_at) == (NOW, applied_at)

    # A rejected person cannot apply again.
    person = make_applicant(tournament=tournament, status=S.DECLINED, last_name="Before")
    with pytest.raises(Rejected):
        apply_again(person)
    person.refresh_from_db()
    assert (person.status, person.last_name) == (S.DECLINED, "Before")
