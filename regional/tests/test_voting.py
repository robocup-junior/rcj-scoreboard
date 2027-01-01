"""An election from the roll to the seat: who has a vote, which keys count, which ballots are
taken, and what closing does with the count."""

import contextlib
import datetime

import pytest
from django.contrib.auth import get_user_model
from django.db import models
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import UserFactory
from regional import board, electorate, leagues, notices
from regional.ballot import lsag, service, tally
from regional.bylaws import template
from regional.models import Ballot, BylawsVersion, Election, KeyCopy, Seat
from regional.tests import voting
from regional.tests.factories import (
    ElectionFactory,
    InstitutionFactory,
    MemberFactory,
    RegionFactory,
    SeatFactory,
    StandInTeamFactory,
)

pytestmark = pytest.mark.django_db


def _refusal(action, *args, **kwargs) -> service.Refused:
    with pytest.raises(service.Refused) as caught:
        action(*args, **kwargs)
    return caught.value


# ---- who votes ----------------------------------------------------------------------------


def test_each_confirmed_team_of_the_league_has_one_vote_cast_by_its_mentor():
    election = ElectionFactory(league="junior-soccer")
    school = InstitutionFactory(region=election.region)
    mentor = UserFactory()
    counted = StandInTeamFactory.create_batch(2, institution=school, mentor=mentor)
    StandInTeamFactory(institution=school, league="junior-rescue")
    StandInTeamFactory(institution=school, confirmed_at=None)
    StandInTeamFactory(institution=InstitutionFactory(region=election.region, confirmed_at=None))
    StandInTeamFactory()  # another region's

    slots = electorate.slots(election)

    assert {slot.key for slot in slots} == {f"team-{team.pk}" for team in counted}
    assert electorate.slots_of(election, mentor) == slots


@pytest.mark.parametrize(
    ("kind", "branch", "voters"),
    [
        (Election.Kind.CHAIR, leagues.JUNIOR, {"Junior", "Both"}),
        (Election.Kind.CHAIR, leagues.MAJOR, {"Major", "Both"}),
        (Election.Kind.MOTION, "", {"Junior", "Major", "Both"}),
    ],
)
def test_a_chair_is_elected_by_the_branch_and_a_motion_decided_by_the_whole_board(
    kind, branch, voters
):
    region = RegionFactory()
    both = MemberFactory(region=region, name="Both")
    SeatFactory(member=MemberFactory(region=region, name="Junior"))
    SeatFactory(member=MemberFactory(region=region, name="Major"), branch=leagues.MAJOR)
    SeatFactory(member=both, role=Seat.Role.LEAGUE_REP, league="junior-soccer")
    SeatFactory(member=both, branch=leagues.MAJOR)
    yesterday = timezone.localdate() - datetime.timedelta(days=1)
    SeatFactory(member=MemberFactory(region=region, name="Past"), ends_on=yesterday)
    election = ElectionFactory(region=region, kind=kind, branch=branch, league="")

    slots = electorate.slots(election)

    assert sorted(slot.name for slot in slots) == sorted(voters)  # each person once
    assert {slot.key for slot in slots} == {electorate.OWN_SLOT}


# ---- the roll -----------------------------------------------------------------------------


def test_the_same_key_entered_twice_is_on_the_roll_once():
    election, *_ = voting.league_election(2, keys=1)
    slot = electorate.slots(election)[0]

    again = voting.enter(election, slot, 0)

    assert (again.seq, election.roll.count()) == (1, 1)


@pytest.mark.parametrize(
    ("who", "key", "replace", "code"),
    [
        (0, voting.key(5), False, "has_key"),
        (1, voting.key(0), False, "key_taken"),
        (1, voting.key(5), True, "no_key"),
        (1, "00" * 32, False, "bad_key"),
        (None, voting.key(5), False, "no_vote"),
    ],
)
def test_a_key_is_not_entered(who, key, replace, code):
    election, *_ = voting.league_election(2, keys=1)
    slots = electorate.slots(election)
    user, slot_key = UserFactory(), slots[0].key
    if who is not None:
        user, slot_key = slots[who].team.mentor, slots[who].key

    refusal = _refusal(service.enter_key, election, user, slot_key, key, replace=replace)

    assert refusal.code == code
    assert election.roll.count() == 1


def test_a_replaced_key_stops_counting_and_the_roll_shows_it():
    election, *_ = voting.league_election(3)
    slot = electorate.slots(election)[0]
    old = service.entry_of(election, slot)
    KeyCopy.objects.create(entry=old, locked="sealed")

    new = voting.enter(election, slot, 7, replace=True)

    old.refresh_from_db()
    entries = list(election.roll.all())
    assert (old.revoked_seq, new.seq, new.reissued) == (4, 4, True)
    assert bytes.fromhex(old.public_key) in service.ring_at(entries, 3)
    assert bytes.fromhex(old.public_key) not in service.ring_at(entries, 4)
    assert len(service.ring_at(entries, 4)) == 3
    assert not KeyCopy.objects.exists()  # the online copy of the old key goes with it


# ---- ballots ------------------------------------------------------------------------------


def test_a_key_votes_once():
    election, first, second = voting.league_election(3)
    voting.vote(election, 0, first)

    refusal = _refusal(voting.vote, election, 0, second)

    assert refusal.code == "already_cast"
    assert list(election.ballots.values_list("option", flat=True)) == [first.pk]


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"option": "the other"}, "bad_signature"),
        ({"option": 0}, "malformed"),
        ({"election": "3b0e8a52-6d1f-4c77-9a40-5f2d8c1e7b96"}, "malformed"),
        ({"roll": 2}, "stale_roll"),
        ({"tag": lsag.key_tag(voting.secret(1), lsag.election_base("x")).hex()}, "bad_signature"),
        ({"s": []}, "bad_signature"),
        ({"c0": "not hex"}, "malformed"),
    ],
)
def test_a_ballot_that_was_changed_is_refused(change, code):
    election, first, second = voting.league_election(3)
    if change.get("option") == "the other":
        change = {"option": second.pk}
    body = voting.changed(voting.ballot(election, 0, first), **change)

    refusal = _refusal(service.cast, election, body)

    assert refusal.code == code
    assert refusal.extra == ({"head": 3} if code == "stale_roll" else {})
    assert not election.ballots.exists()


def test_a_ballot_signed_before_the_roll_changed_is_signed_again():
    election, first, _ = voting.league_election(4, keys=3)
    body = voting.ballot(election, 0, first)
    voting.enter(election, electorate.slots(election)[3], 3)

    refusal = _refusal(service.cast, election, body)
    voting.vote(election, 0, first)

    assert (refusal.code, refusal.extra) == ("stale_roll", {"head": 4})
    assert election.ballots.get().roll_seq == 4


@pytest.mark.parametrize(
    ("teams", "keys", "taken"), [(4, 2, False), (4, 3, True), (2, 2, True), (2, 1, False)]
)
def test_no_ballot_is_taken_until_three_keys_or_every_voter_is_on_the_roll(teams, keys, taken):
    election, first, _ = voting.league_election(teams, keys=keys)

    try:
        voting.vote(election, 0, first)
    except service.Refused as refusal:
        assert refusal.code == "ring_too_small"

    assert election.ballots.exists() is taken


def _copy(election, slot, key_number, locked="locked"):
    user = get_user_model().objects.get(pk=slot.user_id)
    return service.keep_copy(election, user, slot.key, voting.key(key_number), locked)


def test_a_browser_with_a_replaced_key_cannot_overwrite_the_copy_of_the_key_that_counts():
    election, _first, _second = voting.league_election(3)
    slot = electorate.slots(election)[0]
    voting.enter(election, slot, 9, replace=True)
    _copy(election, slot, 9, "copy of key 9")

    refusal = _refusal(_copy, election, slot, 0, "copy of key 0")

    assert refusal.code == "stale_key"
    assert KeyCopy.objects.get().locked == "copy of key 9"


def test_no_key_copy_is_stored_by_a_request_that_read_the_election_before_it_closed():
    election, first, _second = voting.league_election(3)
    stale = Election.objects.get(pk=election.pk)
    voting.vote(election, 0, first)
    service.close(election)

    refusal = _refusal(_copy, stale, electorate.slots(election)[1], 1)

    assert refusal.code == "closed"
    assert not KeyCopy.objects.exists()


def test_ballots_are_taken_only_while_voting_is_open():
    election, first, _ = voting.league_election(3)
    body = voting.ballot(election, 0, first)
    service.close(election)

    assert _refusal(service.cast, election, body).code == "not_open"


def test_a_stored_ballot_names_no_voter_and_no_time():
    kinds = {field.name: type(field) for field in Ballot._meta.get_fields()}

    assert not [
        name
        for name, kind in kinds.items()
        if issubclass(kind, (models.DateField, models.TimeField, models.GenericIPAddressField))
    ]
    assert {name for name, kind in kinds.items() if issubclass(kind, models.ForeignKey)} == {
        "election",
        "option",
    }


def test_the_ballot_box_takes_a_ballot_from_nobody_in_particular():
    """No session and no CSRF token: the signature is what admits a ballot. Until the election
    is closed the box answers one question only, whether a given key's ballot is in it."""
    election, first, _ = voting.league_election(3)
    client = Client(enforce_csrf_checks=True)
    address = {"uid": election.uid}
    tag = lsag.key_tag(voting.secret(0), lsag.election_base(str(election.uid))).hex()

    sent = client.post(
        reverse("regional:ballot_cast", kwargs=address),
        voting.ballot(election, 0, first),
        content_type="application/json",
    )
    box = reverse("regional:ballot_list", kwargs=address)
    during = client.get(box).json()
    mine = client.get(box, {"tag": tag}).json()
    service.close(election)
    after = client.get(box).json()

    assert (sent.status_code, sent.json()) == (200, {"ok": True})
    assert during == {"closed": False, "ballots": []}
    assert mine == {"counted": True}
    assert [ballot["tag"] for ballot in after["ballots"]] == [tag]


def test_the_public_roll_carries_keys_and_no_names():
    election, *_ = voting.league_election(3)

    roll = Client().get(reverse("regional:ballot_roll", kwargs={"uid": election.uid}))

    assert [entry["key"] for entry in roll.json()["roll"]] == [voting.key(n) for n in range(3)]
    for entry in election.roll.all():
        assert entry.voter_name not in roll.content.decode()


# ---- closing ------------------------------------------------------------------------------


def test_closing_seats_the_winner_for_the_term_and_ends_the_term_of_the_one_before():
    election, first, second = voting.league_election(3)
    before = SeatFactory(
        member=MemberFactory(region=election.region),
        role=Seat.Role.LEAGUE_REP,
        league=election.league,
    )
    KeyCopy.objects.create(entry=election.roll.first(), locked="sealed")
    for number, option in enumerate((first, second, first)):
        voting.vote(election, number, option)

    service.close(election)

    today = timezone.localdate()
    seat = Seat.objects.get(election=election)
    before.refresh_from_db()
    assert (seat.member, seat.role, seat.league) == (first.member, "league_rep", election.league)
    assert (seat.starts_on, seat.ends_on) == (today, board.term_end(today, election.term_years))
    assert before.last_day == today - datetime.timedelta(days=1)
    assert not KeyCopy.objects.exists()
    assert election.roll.count() == 3  # the roll stays, for the recount


def test_a_tie_seats_nobody():
    election, first, second = voting.league_election(3)
    voting.vote(election, 0, first)
    voting.vote(election, 1, second)

    closed = service.close(election)

    assert (closed.outcome["decided"], closed.outcome["winner"]) == (False, None)
    assert not Seat.objects.filter(election=election).exists()


@pytest.mark.parametrize(("voted_with_the_old_key", "valid"), [(False, True), (True, False)])
def test_a_result_the_replaced_keys_could_have_turned_seats_nobody(voted_with_the_old_key, valid):
    """Two to one. A key replaced before any ballot was cast leaves no doubt; one replaced
    after its holder may have voted with it leaves one ballot in doubt, as many as the lead."""
    election, first, second = voting.league_election(4)
    if voted_with_the_old_key:
        voting.vote(election, 0, first)
    voting.enter(election, electorate.slots(election)[0], 9, replace=True)
    if not voted_with_the_old_key:
        voting.vote(election, 9, first)
    voting.vote(election, 1, first)
    voting.vote(election, 2, second)

    closed = service.close(election)

    assert (closed.outcome["winner"], closed.outcome["valid"]) == (first.pk, valid)
    assert closed.outcome["contestable"] == (0 if valid else 1)
    assert Seat.objects.filter(election=election).exists() is valid


@pytest.mark.parametrize(
    ("votes", "state"),
    [
        ((service.YES, service.YES, service.NO, service.ABSTAIN), BylawsVersion.State.ADOPTED),
        # More Yes than No, and still short of two thirds.
        ((service.YES,) * 3 + (service.NO,) * 2, BylawsVersion.State.REJECTED),
    ],
)
def test_the_board_adopts_new_bylaws_with_the_majority_the_bylaws_in_force_ask_for(votes, state):
    region = RegionFactory()
    members = [SeatFactory(member=MemberFactory(region=region)).member for _ in votes]
    version = BylawsVersion.objects.create(
        region=region,
        number=1,
        settings={"chair_term_years": 2},
        text="",
        proposed_by=region.created_by,
    )
    motion = service.call_motion(
        region, title="New bylaws", text="", user=region.created_by, bylaws=version
    )
    service.open_voting(motion)
    for number, member in enumerate(members):
        service.enter_key(motion, member.user, electorate.OWN_SLOT, voting.key(number))
    for number, label in enumerate(votes):
        voting.vote(motion, number, motion.options.get(label=label))

    closed = service.close(motion)

    version.refresh_from_db()
    assert (closed.outcome["majority"], version.state) == (tally.TWO_THIRDS, state)
    assert (template.in_force(region)[1] == version) is (state == "adopted")


# ---- standing -----------------------------------------------------------------------------


def _day(text: str) -> datetime.date:
    return datetime.date.fromisoformat(text)


@pytest.mark.parametrize(
    ("terms", "today", "barred"),
    [
        ([("2020-01-01", "2022-12-31")], "2023-01-01", False),
        ([("2020-01-01", "2022-12-31"), ("2023-01-01", "2025-12-31")], "2025-06-01", True),
        ([("2020-01-01", "2022-12-31"), ("2023-01-01", "2025-12-31")], "2026-12-31", True),
        ([("2020-01-01", "2022-12-31"), ("2023-01-01", "2025-12-31")], "2027-01-01", False),
        # Half a year out is no break: the next term is still the second in a row.
        ([("2020-01-01", "2022-12-31"), ("2023-07-01", "2026-06-30")], "2026-07-01", True),
        ([("2020-01-01", "2022-12-31"), ("2024-01-01", "2026-12-31")], "2027-01-01", False),
    ],
)
def test_a_chair_sits_out_a_year_after_two_terms_in_a_row(terms, today, barred):
    member = MemberFactory()
    for start, end in terms:
        SeatFactory(member=member, role=Seat.Role.CHAIR, starts_on=_day(start), ends_on=_day(end))
    # Years as an ordinary board member are no chair terms.
    SeatFactory(member=member, starts_on=_day("2010-01-01"), ends_on=_day("2030-01-01"))

    assert bool(board.chair_bar(member, leagues.JUNIOR, _day(today))) is barred


@pytest.mark.parametrize(
    ("state", "profile_here", "may"),
    [
        (Election.State.ANNOUNCED, True, True),
        (Election.State.ANNOUNCED, False, False),
        (Election.State.VOTING, True, False),
    ],
)
def test_people_of_the_region_stand_until_voting_opens(state, profile_here, may):
    election = ElectionFactory(state=state)
    member = MemberFactory(region=election.region) if profile_here else MemberFactory()

    assert (electorate.standing_bar(election, member) == "") is may


def test_the_choices_do_not_change_for_a_request_that_read_the_election_before_voting_opened():
    election, first, _second = voting.league_election(3)
    voting.vote(election, 0, first)
    # What a candidate's request holds when it fetched the election just before it was opened.
    stale = Election.objects.get(pk=election.pk)
    stale.state = Election.State.ANNOUNCED

    _refusal(service.withdraw, stale, first.member)
    _refusal(service.stand, stale, MemberFactory(region=election.region), "")

    assert Ballot.objects.filter(option=first).count() == 1
    assert election.options.count() == 2


def test_voting_opens_once_somebody_stands():
    election = ElectionFactory()
    StandInTeamFactory(institution=InstitutionFactory(region=election.region))

    without_candidate = _refusal(service.open_voting, election)
    service.stand(election, MemberFactory(region=election.region), "")
    service.open_voting(election)

    assert without_candidate.code == "refused"
    assert Election.objects.get(pk=election.pk).is_open


@pytest.mark.parametrize(
    ("values", "called"),
    [
        ({"kind": Election.Kind.LEAGUE_REP, "league": "junior-soccer"}, False),  # one is running
        ({"kind": Election.Kind.LEAGUE_REP, "league": "junior-rescue"}, True),
        ({"kind": Election.Kind.LEAGUE_REP, "league": leagues.MAJOR_LEAGUES[0].key}, False),
        ({"kind": Election.Kind.CHAIR, "branch": leagues.JUNIOR}, True),
        ({"kind": Election.Kind.CHAIR, "branch": leagues.MAJOR}, False),  # no Major league here
    ],
)
def test_an_election_is_called_for_a_seat_the_region_fills_by_vote(values, called):
    region = RegionFactory(leagues=["junior-soccer", "junior-rescue"])
    ElectionFactory(region=region)
    SeatFactory(member=MemberFactory(region=region))  # somebody to elect the Junior chair

    with contextlib.suppress(service.Refused):
        service.call_election(region, user=region.created_by, **values)

    assert (region.elections.count() == 2) is called


def test_whoever_did_it_is_not_told_about_it(user):
    other = UserFactory()

    notices.tell([user, other], "Ada confirmed the team.", by=user)

    assert not user.pending_toasts.exists()
    assert other.pending_toasts.get().text == "Ada confirmed the team."
