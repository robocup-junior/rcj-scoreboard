"""Votes called together, the voters fixed at opening, late keys, candidates and their
endorsements, the order of a ballot, and votes cast in the open."""

import contextlib
import datetime
import io
import uuid

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from core.models import User
from core.people.profile import VolunteerProfile
from core.tests.factories import UserFactory
from regional import access, electorate, endorsements, leagues, log
from regional.ballot import open_vote, service
from regional.demo import ADMIN, COAST, YOU
from regional.models import Election, Endorsement, Institution, OpenVote, Option, Region
from regional.tests import voting
from regional.tests.factories import (
    ElectionFactory,
    InstitutionFactory,
    MemberFactory,
    RegionFactory,
    SeatFactory,
    StandInTeamFactory,
)
from regional.views.elections import shown_to

pytestmark = pytest.mark.django_db


def _refusal(action, *args, **kwargs) -> service.Refused:
    with pytest.raises(service.Refused) as caught:
        action(*args, **kwargs)
    return caught.value


# ---- the demo -----------------------------------------------------------------------------


@pytest.mark.sweep
def test_the_demo_has_a_vote_for_each_thing_to_try(settings):
    """Slow (a few seconds): the invented voters' ballots are signed in Python."""
    settings.DEBUG = True
    call_command("seed_regional_demo", stdout=io.StringIO())
    votes = Election.objects.filter(region__slug=COAST)
    rescue = votes.get(league="junior-rescue")
    chair = votes.get(kind=Election.Kind.CHAIR)
    motion = votes.get(kind=Election.Kind.MOTION)
    tomas = rescue.options.get(member__user__email="tomas@example.org")

    # Three votes called together: one announced, one secret and one open being voted on.
    assert {vote.announcement for vote in (rescue, chair, motion)} == {rescue.announcement}
    assert [vote.state for vote in (rescue, chair, motion)] == ["announced", "voting", "voting"]
    assert (chair.ballot, motion.ballot) == (Election.Mode.SECRET, Election.Mode.OPEN)
    assert [row.group_name for row in endorsements.listed(rescue)[tomas.pk]] == ["volunteer", ""]
    # Your own key comes after two ballots, and two of the board have voted in the open.
    assert (chair.ballots.count(), motion.open_votes.count()) == (2, 2)
    assert not chair.roll.filter(user__email=YOU).exists()
    assert votes.get(league="junior-soccer").outcome["valid"]
    # Both kinds of log have lines to read.
    admin = User.objects.get(email=ADMIN)
    school = Institution.objects.get(name="Amber Hills Grammar School")
    assert log.region_log(votes[0].region, admin).lines
    assert log.institution_log(school, admin).lines

    call_command("seed_regional_demo", "--vote", stdout=io.StringIO())

    assert (chair.ballots.count(), motion.open_votes.count()) == (3, 5)


# ---- calling ------------------------------------------------------------------------------


@pytest.mark.parametrize(("junior_board", "called"), [(True, 3), (False, 0)])
def test_votes_called_together_share_one_announcement_and_one_refusal_calls_none(
    junior_board, called
):
    """A chair is elected by the board members of the branch: with none, that vote is refused,
    and the votes ticked with it are not called either."""
    region = RegionFactory()
    if junior_board:
        SeatFactory(member=MemberFactory(region=region))

    with contextlib.suppress(service.Refused):
        service.call_votes(
            region,
            user=region.created_by,
            elections=[
                {"kind": Election.Kind.LEAGUE_REP, "league": "junior-soccer"},
                {"kind": Election.Kind.CHAIR, "branch": leagues.JUNIOR},
            ],
            motion={"title": "Budget", "text": "Spend it."},
        )
    alone = service.call_motion(region, title="Venue", text="", user=region.created_by)

    together = region.elections.exclude(pk=alone.pk)
    assert together.count() == called
    assert len({election.announcement for election in together}) == bool(called)
    assert alone.announcement not in {election.announcement for election in together}


# ---- the voters ---------------------------------------------------------------------------


def test_a_team_confirmed_after_voting_opened_has_no_vote():
    election, *_ = voting.league_election(2)
    later = StandInTeamFactory(institution=election.region.institutions.get())

    refusal = _refusal(service.enter_key, election, later.mentor, f"team-{later.pk}", voting.key(5))

    assert refusal.code == "no_vote"
    assert (len(electorate.slots(election)), len(service.slots(election))) == (3, 2)
    assert service.count(election)["electorate"] == 2


def test_a_seat_that_ends_during_the_vote_keeps_its_vote_and_one_that_starts_gets_none():
    region = RegionFactory()
    leaving, staying = (SeatFactory(member=MemberFactory(region=region)) for _ in range(2))
    motion = service.call_motion(region, title="Budget", text="", user=region.created_by)
    service.open_voting(motion)
    leaving.left_on = timezone.localdate() - datetime.timedelta(days=1)
    leaving.save()
    joining = SeatFactory(member=MemberFactory(region=region))

    entry = service.enter_key(motion, leaving.member.user, electorate.OWN_SLOT, voting.key(0))
    refusal = _refusal(
        service.enter_key, motion, joining.member.user, electorate.OWN_SLOT, voting.key(1)
    )

    assert entry.voter.user == leaving.member.user
    assert refusal.code == "no_vote"
    assert {voter.user for voter in motion.voters.all()} == {
        leaving.member.user,
        staying.member.user,
    }


def test_a_key_entered_for_somebody_who_has_no_vote_at_opening_never_counts():
    election = ElectionFactory()
    teams = StandInTeamFactory.create_batch(
        3, institution=InstitutionFactory(region=election.region)
    )
    service.stand(election, MemberFactory(region=election.region), "")
    for number, slot in enumerate(electorate.slots(election)):
        voting.enter(election, slot, number)
    teams[0].confirmed_at = None
    teams[0].save()

    service.open_voting(election)

    entries = list(election.roll.all())
    kept = [entry for entry in entries if entry.team != teams[0]]
    assert [entry.never_counted for entry in entries if entry not in kept] == [True]
    assert {entry.voter.team for entry in kept} == set(teams[1:])
    assert service.ring_at(entries, 3) == [bytes.fromhex(entry.public_key) for entry in kept]
    assert service.count(election)["reissues"] == 0


def test_a_key_entered_after_voting_opened_is_taken_and_marked_as_late():
    election, first, _ = voting.league_election(4, keys=3)
    voting.vote(election, 0, first)

    late = voting.enter(election, service.slots(election)[3], 3)
    voting.vote(election, 3, first)

    assert [entry.late for entry in election.roll.all()] == [False, False, False, True]
    # What the voter is warned about: one ballot was in the box before the key was there.
    assert service.cast_before(election, late) == 1
    assert election.ballots.count() == 2


# ---- candidates and endorsements ----------------------------------------------------------


def test_a_candidacy_the_rules_bar_is_refused_with_their_reason(monkeypatch):
    election = ElectionFactory()
    monkeypatch.setattr(electorate, "standing_bar", lambda election, member: "The rules say no.")

    refusal = _refusal(service.stand, election, MemberFactory(region=election.region), "")

    assert refusal.message == "The rules say no."
    assert not election.options.exists()


@pytest.mark.parametrize(
    ("who", "state", "endorsed"),
    [
        ("anybody", Election.State.ANNOUNCED, True),
        ("anybody", Election.State.VOTING, False),
        ("the candidate", Election.State.ANNOUNCED, False),
    ],
)
def test_anybody_but_the_candidate_endorses_once_until_voting_opens(who, state, endorsed):
    election = ElectionFactory()
    option = service.stand(election, MemberFactory(region=election.region), "")
    election.state = state
    election.save()
    option = Option.objects.get(pk=option.pk)
    user = option.member.user if who == "the candidate" else UserFactory()

    for _ in range(2):
        with contextlib.suppress(service.Refused):
            endorsements.endorse(option, user)

    assert Endorsement.objects.filter(option=option, user=user).count() == endorsed


def test_endorsements_are_listed_by_group_and_then_by_time():
    election = ElectionFactory()
    option = service.stand(election, MemberFactory(region=election.region), "")
    first, volunteer, taken_back, last = UserFactory.create_batch(4)
    VolunteerProfile.objects.create(user=volunteer)
    for user in (first, volunteer, taken_back, last):
        endorsements.endorse(option, user)

    endorsements.take_back(option, taken_back)

    listed = endorsements.listed(election)[option.pk]
    assert [(row.user, row.group_name) for row in listed] == [
        (volunteer, "volunteer"),
        (first, ""),
        (last, ""),
    ]


@pytest.mark.parametrize(
    ("state", "signed_in", "status"),
    [
        (Region.State.FOUNDING, True, 200),
        (Region.State.DECLINED, True, 404),
        (Region.State.DECLINED, False, 404),
    ],
)
def test_anybody_with_an_account_opens_an_election_and_endorses_a_candidate(
    client, state, signed_in, status
):
    election = ElectionFactory(region=RegionFactory(state=state))
    option = service.stand(election, MemberFactory(region=election.region), "")
    if signed_in:
        client.force_login(UserFactory())
    address = [election.region.slug, election.pk]

    page = client.get(reverse("regional:election", args=address))
    client.post(reverse("regional:election_endorse", args=address), {"option": option.pk})
    given = option.endorsements.count()
    client.post(
        reverse("regional:election_endorse", args=address),
        {"option": option.pk, "take_back": "1"},
    )

    assert page.status_code == status
    assert (given, option.endorsements.count()) == (int(status == 200), 0)


@pytest.mark.parametrize(
    ("kind", "state", "viewer", "shown"),
    [
        (Election.Kind.LEAGUE_REP, Election.State.ANNOUNCED, "account", True),
        (Election.Kind.CHAIR, Election.State.VOTING, "account", True),
        (Election.Kind.MOTION, Election.State.VOTING, "account", False),
        (Election.Kind.MOTION, Election.State.CLOSED, "account", True),
        (Election.Kind.LEAGUE_REP, Election.State.VOTING, "visitor", False),
        (Election.Kind.LEAGUE_REP, Election.State.CLOSED, "visitor", True),
        (Election.Kind.MOTION, Election.State.VOTING, "participant", True),
    ],
)
def test_people_outside_the_region_see_closed_votes_and_with_an_account_elections_of_people(
    kind, state, viewer, shown
):
    election = Election(kind=kind, state=state)
    standing = access.Standing(mentor=viewer == "participant")
    user = AnonymousUser() if viewer == "visitor" else User()

    assert shown_to(election, standing, user) is shown


# ---- the order of a ballot ----------------------------------------------------------------


def test_a_ballot_lists_the_candidates_in_an_order_of_the_voters_own():
    election = Election(kind=Election.Kind.LEAGUE_REP, uid=uuid.UUID(int=7))
    candidates = [Option(pk=number, label=f"Candidate {number}") for number in range(1, 7)]
    voters = [electorate.Slot(f"team-{number}", "", user_id=number) for number in range(1, 6)]

    orders = [service.ballot_order(election, voter, candidates) for voter in voters]
    again = [service.ballot_order(election, voter, candidates[::-1]) for voter in voters]

    assert orders == again  # stable for each voter, whatever order the candidates come in
    assert len({tuple(option.pk for option in order) for order in orders}) > 1
    assert all(sorted(order, key=lambda option: option.pk) == candidates for order in orders)
    motion = Election(kind=Election.Kind.MOTION, uid=election.uid)
    assert service.ballot_order(motion, voters[0], candidates) == candidates


# ---- open votes ---------------------------------------------------------------------------


def test_an_open_vote_is_cast_once_under_the_voters_name_and_counted():
    """The bylaws in force say how each kind of vote is cast: here motions in the open, and
    elections of people by secret ballot as long as the bylaws say nothing else."""
    motion, (chair, second, third) = voting.open_motion(3)
    yes, no = (motion.options.get(label=label) for label in (service.YES, service.NO))
    election = service.call_election(
        motion.region,
        kind=Election.Kind.LEAGUE_REP,
        league="junior-soccer",
        user=motion.created_by,
    )

    for user, option in ((chair, yes), (second, no), (third, yes)):
        open_vote.cast(motion, user, electorate.OWN_SLOT, option)
    again = _refusal(open_vote.cast, motion, chair, electorate.OWN_SLOT, no)
    outsider = _refusal(open_vote.cast, motion, UserFactory(), electorate.OWN_SLOT, yes)
    closed = service.close(motion)

    assert (motion.ballot, election.ballot) == (Election.Mode.OPEN, Election.Mode.SECRET)
    assert (again.code, outsider.code) == ("cast", "no_vote")
    assert [(voter.user, voter.vote.option) for voter in open_vote.votes(motion)] == [
        (chair, yes),
        (second, no),
        (third, yes),
    ]
    assert (closed.outcome["passed"], closed.outcome["ballots"]) == (True, 3)
    assert closed.outcome["counts"][str(yes.pk)] == 2
    assert not motion.ballots.exists()


@pytest.mark.parametrize(("casting_vote", "passed"), [(True, True), (False, False)])
def test_the_chairs_own_vote_decides_a_tied_open_vote_when_the_bylaws_say_so(casting_vote, passed):
    motion, (chair, member) = voting.open_motion(2, casting_vote=casting_vote)
    yes, no = (motion.options.get(label=label) for label in (service.YES, service.NO))
    open_vote.cast(motion, chair, electorate.OWN_SLOT, yes)
    open_vote.cast(motion, member, electorate.OWN_SLOT, no)

    closed = service.close(motion)

    assert closed.outcome["passed"] is passed
    assert closed.outcome.get("casting", False) is casting_vote


def test_an_open_vote_has_no_roll_no_keys_and_no_ballot_box(client):
    motion, (voter, _other) = voting.open_motion(2)
    client.force_login(voter)
    by_name = {"uid": motion.uid}
    by_page = {"slug": motion.region.slug, "pk": motion.pk}
    key = {"slot": electorate.OWN_SLOT, "key": voting.key(0)}

    answers = [
        client.get(reverse("regional:ballot_roll", kwargs=by_name)),
        client.post(reverse("regional:ballot_cast", kwargs=by_name), b"{}", "application/json"),
        client.get(reverse("regional:ballot_list", kwargs=by_name)),
        client.get(reverse("regional:election_key", kwargs=by_page)),
        client.post(
            reverse("regional:election_key_register", kwargs=by_page), key, "application/json"
        ),
        client.get(reverse("regional:election_key_copy", kwargs=by_page)),
    ]

    assert [answer.status_code for answer in answers] == [404] * 6
    assert not motion.roll.exists()


def test_a_vote_is_cast_in_the_open_on_its_page_and_never_in_a_secret_ballot(client):
    motion, (voter, _other) = voting.open_motion(2)
    secret, first, _second = voting.league_election(1)
    mentor = service.slots(secret)[0]
    client.force_login(voter)

    client.post(
        reverse("regional:election_vote", args=[motion.region.slug, motion.pk]),
        {"slot": electorate.OWN_SLOT, "option": motion.options.get(label=service.NO).pk},
    )
    page = client.get(reverse("regional:election", args=[motion.region.slug, motion.pk]))
    refusal = _refusal(
        open_vote.cast, secret, User.objects.get(pk=mentor.user_id), mentor.key, first
    )

    assert OpenVote.objects.get().voter.user == voter
    assert [mine.vote.option.label for mine in page.context["my_open_votes"]] == [service.NO]
    assert refusal.code == "secret"
