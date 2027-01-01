"""The audit log of the regions: what is written, masked and never written, how an entry reads
on a log page, and who reads the log of a region and of an institution."""

import datetime
import json

import pytest
from auditlog.models import LogEntry
from django.contrib.contenttypes.models import ContentType
from django.core import mail
from django.http import Http404
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import UserFactory
from regional import electorate, founding, institutions, invitations, leagues, log
from regional.ballot import open_vote, service
from regional.bylaws import clauses, drafts
from regional.models import (
    Ballot,
    BylawsVersion,
    Election,
    Invitation,
    KeyCopy,
    Member,
    Profile,
    Region,
    RollEntry,
    Seat,
    Voter,
)
from regional.tests import voting
from regional.tests.factories import (
    InstitutionFactory,
    MemberFactory,
    RegionFactory,
    SeatFactory,
    StandInTeamFactory,
)

pytestmark = pytest.mark.django_db

GRACE = "grace@example.org"
MAJOR_SEAT = {"role": Seat.Role.MEMBER, "branch": leagues.MAJOR, "league": ""}


@pytest.fixture(autouse=True)
def _site_address(settings):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example"


def _person(first: str, last: str, **values):
    return UserFactory(first_name=first, last_name=last, **values)


def _admin():
    return _person("Site", "Admin", is_superuser=True)


def _texts(found: log.Log) -> list[str]:
    return [line.text for line in found.lines]


def _regional_entries():
    types = [
        content_type
        for content_type in ContentType.objects.all()
        if content_type.app_label == "regional"
    ]
    return LogEntry.objects.filter(content_type__in=types)


def _stored(entries) -> str:
    """Everything the entries hold, as one text to search."""
    return json.dumps(
        [[entry.object_repr, entry.changes, entry.additional_data] for entry in entries]
    )


def _invite(region, by, *, kind=invitations.BOARD_SEAT, institution=None) -> Invitation:
    seat = {**MAJOR_SEAT, "starts_on": timezone.localdate()}
    with log.acting(by):
        if kind == invitations.BOARD_SEAT:
            return invitations.invite(region, by, GRACE, kind, seat=seat)
        return invitations.invite(region, by, GRACE, kind, institution=institution)


# ---- secret ballots -----------------------------------------------------------------------


def test_a_secret_ballot_leaves_no_entry_and_none_that_names_its_voter_beside_it():
    """The ballot is sent by the voter's own signed-in browser, so the request has an account
    the log could name. Nothing is written: not for the ballot, and not for any other row at
    the moment it is cast."""
    election, first, _second = voting.league_election(3)
    voter = election.voters.first().user
    reader = _admin()
    client = Client()
    client.force_login(voter)
    before = list(LogEntry.objects.order_by("pk").values_list("pk", flat=True))
    lines_before = log.region_log(election.region, reader).lines

    sent = client.post(
        reverse("regional:ballot_cast", kwargs={"uid": election.uid}),
        voting.ballot(election, 0, first),
        content_type="application/json",
    )

    assert sent.status_code == 200
    assert Ballot.objects.filter(election=election).count() == 1
    assert list(LogEntry.objects.order_by("pk").values_list("pk", flat=True)) == before
    assert log.region_log(election.region, reader).lines == lines_before
    # The rows around the cast: the newest entries are the opening of the vote, and none of
    # them was written for the voter's account.
    around = LogEntry.objects.order_by("-pk")[:5]
    assert not [entry for entry in around if entry.actor_id == voter.pk]


def test_ballots_and_key_copies_are_never_logged_whatever_happens_to_them():
    election, first, _second = voting.league_election(3)
    voter = election.voters.first()
    voting.vote(election, 0, first)
    assert service.keep_copy(election, voter.user, voter.key, voting.key(0), "locked")
    service.close(election)  # deletes the copies
    tag = Ballot.objects.get(election=election).key_image
    election.delete()  # and the ballots with the election

    unlogged = ContentType.objects.get_for_models(Ballot, KeyCopy).values()
    assert not LogEntry.objects.filter(content_type__in=unlogged).exists()
    assert tag not in _stored(LogEntry.objects.all())


def test_a_key_on_the_roll_is_logged_without_the_key():
    election, _first, _second = voting.league_election(3, keys=2)
    late = list(election.voters.all())[2]
    with log.acting(late.user):
        service.enter_key(election, late.user, late.key, voting.key(2))

    found = log.region_log(election.region, _admin())

    assert found.lines[0].text == (
        f"Entered a key on the roll of “{election.title}” for {late.name}, after voting had opened."
    )
    entries = LogEntry.objects.get_for_model(RollEntry)
    assert entries.count() >= 3
    assert not [key for key in map(voting.key, range(3)) if key in _stored(entries)]


# ---- open votes ---------------------------------------------------------------------------


def test_an_open_vote_is_logged_with_its_voter_and_its_choice():
    motion, (chair, *_others) = voting.open_motion(3)
    chair.first_name, chair.last_name = "Hana", "Sato"
    chair.save()
    with log.acting(chair):
        vote = open_vote.cast(motion, chair, electorate.OWN_SLOT, motion.options.get(label="No"))

    line = log.region_log(motion.region, _admin()).lines[0]
    entry = LogEntry.objects.get_for_object(vote).get()

    assert (line.who, line.text, line.note) == ("Hana Sato", "Voted No on “Budget”.", "Open vote.")
    assert entry.actor == chair
    assert entry.changes_dict["voter"][1] == str(vote.voter_id)
    assert entry.changes_dict["option"][1] == str(vote.option_id)


# ---- masked -------------------------------------------------------------------------------


def test_addresses_tokens_messages_and_contact_lines_are_not_readable_in_the_log():
    region = RegionFactory()
    school = InstitutionFactory(region=region)
    invitation = _invite(region, region.created_by)
    asker = UserFactory()
    institutions.ask(school, asker, "I am the deputy head, room 12.")
    Profile.objects.create(user=asker, affiliation="A school", contact="+43 1 234 567")

    entries = _regional_entries()
    stored = _stored(entries)
    sent = LogEntry.objects.get_for_object(invitation).get()

    assert sent.changes_dict["email"] == ["None", "[redacted]"]
    assert "token_hash" not in sent.changes_dict
    for secret in (GRACE, invitation.token_hash, "deputy head", "234 567"):
        assert secret not in stored


# ---- sentences ----------------------------------------------------------------------------


def _decided(action, **values):
    def act(admin):
        region = RegionFactory(state=Region.State.FOUNDING)
        with log.acting(admin):
            founding.decide(region, admin, action, **values)
        return region

    return act


def _institution_confirmed(admin):
    school = InstitutionFactory(name="Hill School", confirmed_at=None)
    with log.acting(admin):
        institutions.confirm_institution(school, admin)
    return school.region


def _team_confirmed(admin):
    team = StandInTeamFactory(name="Sparks", institution__name="Hill School", confirmed_at=None)
    with log.acting(admin):
        institutions.confirm_team(team, admin)
    return team.region


def _request(accept):
    def act(admin):
        school = InstitutionFactory(name="Hill School")
        asker = _person("Noor", "Amari")
        decider = institutions.admins_of(school)[0]
        with log.acting(asker):
            institutions.ask(school, asker, "I teach there.")
        row = institutions.requests_for(school).get()
        with log.acting(decider):
            assert institutions.decide(school, row.pk, decider, accept=accept)
        return school.region

    return act


def _invitation_sent(admin):
    region = RegionFactory()
    _invite(region, admin)
    return region


def _invitation_accepted(admin):
    region = RegionFactory()
    invitation = _invite(region, admin)
    grace = UserFactory(email=GRACE)
    with log.acting(grace):
        invitations.accept(invitation, grace)
    return region


def _invitation_taken_back(admin):
    region = RegionFactory()
    invitation = _invite(region, admin)
    with log.acting(admin):
        assert invitations.take_back(invitation)
    return region


def _votes_called(admin):
    region = RegionFactory()
    with log.acting(admin):
        service.call_votes(
            region,
            user=admin,
            elections=[{"kind": Election.Kind.LEAGUE_REP, "league": "junior-soccer"}],
            motion={"title": "Budget", "text": "Spend it."},
        )
    return region


def _voting(close):
    def act(admin):
        election, first, _second = voting.league_election(2)
        if close:
            voting.vote(election, 0, first)
            with log.acting(admin):
                service.close(election)
        return election.region

    return act


def _draft(admin, region=None, **changes) -> BylawsVersion:
    region = region or RegionFactory()
    draft = drafts.new_draft(region, admin)
    draft.settings = {**draft.settings, "chair_term_years": 1}
    for name, value in changes.items():
        setattr(draft, name, value)
    with log.acting(admin):
        draft.save()
    return draft


def _draft_sent(admin):
    draft = _draft(admin)
    draft.feedback_sent_on = timezone.localdate()
    with log.acting(admin):
        draft.save()
    return draft.region


def _bylaws_proposed(admin):
    draft = _draft(admin)
    with log.acting(admin):
        drafts.propose(draft, admin)
    return draft.region


def _bylaws_adopted(admin):
    region = RegionFactory()
    members = [SeatFactory(member=MemberFactory(region=region)).member for _ in range(3)]
    draft = _draft(admin, region)
    with log.acting(admin):
        motion = drafts.propose(draft, admin)
        service.open_voting(motion)
    for number, member in enumerate(members):
        service.enter_key(motion, member.user, electorate.OWN_SLOT, voting.key(number))
    for number in range(3):
        voting.vote(motion, number, motion.options.get(label=service.YES))
    with log.acting(admin):
        service.close(motion)
    return region


def _check_failed_at_save(admin):
    return _draft(admin, changed_clauses=[clauses.REQUIRED[0].key]).region


@pytest.mark.parametrize(
    ("act", "sentence"),
    [
        (_decided(founding.CHECK, note=""), "Marked the region as checked."),
        (
            _decided(founding.OVERRULE, note="", reason="The schools confirm in January."),
            "Marked the region as checked, overruling “a founder who acts for a confirmed "
            "institution or mentors a confirmed team”, “3 confirmed institutions with a "
            "letter of intent (0 so far)”, “a confirmed team in Junior Soccer” and “a "
            "confirmed team in Junior Rescue”: “The schools confirm in January.”",
        ),
        (
            _decided(founding.DECLINE, note="Too few teams."),
            "Declined the region: “Too few teams.”",
        ),
        (_institution_confirmed, "Confirmed the institution Hill School."),
        (_team_confirmed, "Confirmed the team Sparks at Hill School."),
        (
            _request(True),
            "Accepted the request of Noor Amari to act for the institution Hill School.",
        ),
        (
            _request(False),
            "Declined the request of Noor Amari to act for the institution Hill School.",
        ),
        (_invitation_sent, f"Invited {GRACE} to the board: Member, Major."),
        (_invitation_accepted, "Accepted the invitation to the board: Member, Major."),
        (
            _invitation_taken_back,
            f"Took back the invitation of {GRACE} to the board: Member, Major.",
        ),
        (_votes_called, "Called the vote “Junior Soccer representative”."),
        (_votes_called, "Called the vote “Budget”."),
        (_voting(False), "Opened voting on “Junior Soccer representative”. Voters fixed: "),
        (_voting(True), "Closed voting on “Junior Soccer representative”. Counted: "),
        (_draft_sent, "Sent the draft of bylaws version 1 for feedback."),
        (_bylaws_proposed, "Proposed bylaws version 1 to the board."),
        (_bylaws_adopted, "Closed the vote that adopted bylaws version 1."),
        (
            _check_failed_at_save,
            "Started a draft of bylaws version 1. Saved although it goes against what the "
            f"Federation requires: {clauses.REQUIRED[0].place}.",
        ),
    ],
)
def test_an_action_reads_as_a_sentence_in_the_log_of_its_region(act, sentence):
    admin = _admin()
    region = act(admin)

    texts = _texts(log.region_log(region, admin))

    assert [text for text in texts if text.startswith(sentence)], texts


def test_opening_names_the_voters_it_fixed_and_closing_the_count():
    election, first, second = voting.league_election(2)
    voting.vote(election, 0, first)
    service.close(election)
    names = ", ".join(voter.name for voter in election.voters.all())

    closed, *_rest, opened = [
        text for text in _texts(log.region_log(election.region, _admin())) if "voting on" in text
    ]

    assert opened == f"Opened voting on “{election.title}”. Voters fixed: {names}."
    assert closed == (
        f"Closed voting on “{election.title}”. Counted: {first.label} 1, {second.label} 0. "
        f"{first.label} was elected."
    )
    # The voters are logged row by row and are no lines of their own.
    voters = set(LogEntry.objects.get_for_model(Voter).values_list("pk", flat=True))
    assert len(voters) == 2
    assert not voters & {line.entry for line in log.region_log(election.region, _admin()).lines}


def test_an_entry_names_who_did_it():
    region = RegionFactory(state=Region.State.FOUNDING)
    admin = _admin()
    with log.acting(admin):
        founding.decide(region, admin, founding.DECLINE, note="Too few teams.")

    line = log.region_log(region, admin).lines[0]

    assert (line.who, LogEntry.objects.get(pk=line.entry).actor) == ("Site Admin", admin)


# ---- who reads ----------------------------------------------------------------------------


def _reader(role: str, region, school):
    """Somebody with the part ``role`` in the region."""
    user = UserFactory()
    if role == "site admin":
        user.is_superuser = True
        user.save()
    elif role == "founder":
        MemberFactory(region=region, user=user, founder=Member.Founder.YES)
    elif role == "chair":
        SeatFactory(member=MemberFactory(region=region, user=user), role=Seat.Role.CHAIR)
    elif role == "board member":
        SeatFactory(member=MemberFactory(region=region, user=user))
    elif role == "former board member":
        SeatFactory(
            member=MemberFactory(region=region, user=user),
            left_on=timezone.localdate() - datetime.timedelta(days=2),
        )
    elif role == "institution admin":
        institutions.add_admin(school, user)
    elif role == "admin of another institution":
        institutions.add_admin(InstitutionFactory(region=region), user)
    elif role == "mentor":
        StandInTeamFactory(institution=school, mentor=user)
    elif role == "asked to join":
        MemberFactory(region=region, user=user, founder=Member.Founder.ASKED)
    return user


def _read(read, *args) -> bool:
    try:
        read(*args)
    except Http404:
        return False
    return True


@pytest.mark.parametrize(
    ("role", "region_log", "institution_log"),
    [
        ("site admin", True, True),
        ("founder", True, True),
        ("chair", True, True),
        ("board member", True, True),
        ("institution admin", False, True),
        ("former board member", False, False),
        ("admin of another institution", False, False),
        ("mentor", False, False),
        ("asked to join", False, False),
        ("nobody", False, False),
    ],
)
def test_who_reads_the_log_of_a_region_and_of_an_institution(role, region_log, institution_log):
    region = RegionFactory()
    school = InstitutionFactory(region=region)
    user = _reader(role, region, school)

    assert _read(log.region_log, region, user) is region_log
    assert _read(log.institution_log, school, user) is institution_log


def _signed_twice():
    """An institution whose admin, Petra Lang, signed a letter and then signed a changed one."""
    petra = _person("Petra", "Lang")
    school = InstitutionFactory(
        name="Hill School",
        admin=petra,
        letter_leagues=[],
        letter_resources="",
        letter_roadmap="",
        letter_signed_at=None,
        letter_signed_name="",
    )
    for chosen in (["junior-soccer"], ["junior-soccer", "junior-rescue"]):
        school.letter_leagues = chosen
        school.letter_resources = "The sports hall for two days each spring."
        school.letter_roadmap = "A regional tournament from 2028."
        school.letter_signed_name = "Petra Lang, head of school"
        with log.acting(petra):
            institutions.sign_letter(school, petra)
    return school, petra


def test_every_signing_keeps_the_whole_letter_for_the_institution_and_site_admins():
    school, petra = _signed_twice()

    for reader in (petra, _admin()):
        again, first = [line for line in log.institution_log(school, reader).lines if line.letter]
        assert first.text == "Signed the letter of intent."
        assert first.letter == log.Letter(
            leagues=["Junior Soccer"],
            resources="The sports hall for two days each spring.",
            roadmap="A regional tournament from 2028.",
            signed_name="Petra Lang, head of school",
        )
        assert again.text == (
            "Signed the letter of intent again. Leagues changed from “Junior Soccer” to "
            "“Junior Soccer, Junior Rescue”."
        )
        # The second entry holds the parts that did not change too.
        assert again.letter.resources == first.letter.resources
        assert again.letter.leagues == ["Junior Soccer", "Junior Rescue"]
        assert (first.who, again.who) == ("Petra Lang", "Petra Lang")


def test_founders_and_the_board_read_that_a_letter_was_signed_and_never_the_letter():
    school, _petra = _signed_twice()
    founder = _reader("founder", school.region, school)
    member = _reader("board member", school.region, school)

    for reader in (founder, member):
        for found in (
            log.institution_log(school, reader),
            log.region_log(school.region, reader),
        ):
            signings = [line for line in found.lines if "letter" in line.text]
            assert {line.text.replace(" of Hill School", "") for line in signings} == {
                "Signed the letter of intent.",
                "Signed the letter of intent again.",
            }
            assert {(line.who, line.letter) for line in signings} == {("Petra Lang", None)}
            assert "sports hall" not in repr(found)
    # Nor does a site admin read a letter in the region's log: it is in the institution's.
    assert "sports hall" not in repr(log.region_log(school.region, _admin()))


def test_the_page_of_an_institution_can_say_when_the_letter_before_was_signed():
    school, _petra = _signed_twice()
    first, second = (
        LogEntry.objects.get_for_object(school)
        .filter(changes__has_key="letter_signed_at", action=LogEntry.Action.UPDATE)
        .order_by("pk")
    )
    once = InstitutionFactory()

    replaced = log.letter_replaced(school)

    assert abs((replaced - first.timestamp).total_seconds()) < 5
    assert replaced < second.timestamp
    assert log.letter_replaced(once) is None


def test_only_a_site_admin_reads_e_mail_addresses_and_invited_addresses_go_to_who_sent_such():
    """The log names people. An account without a name shows the part of its address before
    the @, as the region's pages do, and the whole address only to a site admin. The address
    an invitation went to is read by who could see the invitation: for the board the
    region's founders and chairs, for an institution its admins."""
    region = RegionFactory()
    school = InstitutionFactory(region=region, name="Hill School")
    school_admin = institutions.admins_of(school)[0]
    nameless = UserFactory(email="office@school.example")
    MemberFactory(region=region, user=nameless, founder=Member.Founder.YES)
    nameless.first_name = nameless.last_name = ""
    nameless.save()
    _invite(region, nameless)
    with log.acting(nameless):
        mail.outbox.clear()
        invitations.invite(
            region,
            nameless,
            "t.berger@school.example",
            invitations.INSTITUTION_ADMIN,
            institution=school,
        )
    founder = _reader("founder", region, school)
    member = _reader("board member", region, school)
    board = "Invited {} to the board: Member, Major."
    acting = "Invited {} to act for the institution Hill School."

    def read(found):
        return {(line.who, line.text) for line in found.lines if line.text.startswith("Invited")}

    assert read(log.region_log(region, _admin())) == {
        ("office@school.example", board.format(GRACE)),
        ("office@school.example", acting.format("t.berger@school.example")),
    }
    assert read(log.region_log(region, founder)) == {
        ("office", board.format(GRACE)),
        ("office", acting.format("a person")),
    }
    assert read(log.region_log(region, member)) == {
        ("office", board.format("a person")),
        ("office", acting.format("a person")),
    }
    own = "Invited {} to act for the institution."
    assert read(log.institution_log(school, school_admin)) == {
        ("office", own.format("t.berger@school.example"))
    }
    assert read(log.institution_log(school, founder)) == {("office", own.format("a person"))}
    for reader in (founder, member):
        assert "@" not in repr(log.region_log(region, reader)).replace(GRACE, "")


def test_the_log_of_an_institution_holds_its_own_entries_and_no_other_institutions():
    region = RegionFactory()
    admin = _admin()
    school = InstitutionFactory(region=region, name="Hill School")
    other = InstitutionFactory(region=region, name="Lake School")
    with log.acting(admin):
        institutions.confirm_institution(other, admin)
        institutions.confirm_team(
            StandInTeamFactory(institution=school, name="Sparks", confirmed_at=None), admin
        )

    texts = _texts(log.institution_log(school, admin))

    assert texts[0] == "Confirmed the team Sparks."
    assert "Registered the institution." in texts
    assert not [
        text for text in texts if "Lake School" in text or "Confirmed the institution" in text
    ]
    assert "Confirmed the institution Lake School." in _texts(log.region_log(region, admin))


# ---- pages --------------------------------------------------------------------------------


def _get(user, name: str, *args):
    client = Client()
    if user:
        client.force_login(user)
    return client.get(reverse(f"regional:{name}", args=args))


def test_the_log_page_of_a_region_is_for_its_insiders():
    region = RegionFactory(state=Region.State.FOUNDING)
    admin = _admin()
    with log.acting(admin):
        founding.decide(region, admin, founding.DECLINE, note="Too few teams.")
    region.state = Region.State.FOUNDING
    region.save()
    school = InstitutionFactory(region=region)
    founder = _reader("founder", region, school)
    mentor = _reader("mentor", region, school)

    page = _get(founder, "log", region.slug)

    content = page.content.decode()
    assert page.status_code == 200
    assert "Declined the region:" in content
    assert "Secret ballots are never in the log" in content
    assert _get(mentor, "log", region.slug).status_code == 404
    signed_out = _get(None, "log", region.slug)
    assert signed_out.status_code == 302
    assert "/accounts/login/" in signed_out.url


def test_the_log_page_of_an_institution_shows_the_letter_to_its_admin_only():
    school, admin = _signed_twice()
    region = school.region
    founder = _reader("founder", region, school)
    mentor = _reader("mentor", region, school)
    args = (region.slug, school.pk)

    own = _get(admin, "institution_log", *args)
    theirs = _get(founder, "institution_log", *args)

    assert own.status_code == theirs.status_code == 200
    assert "Show the letter as signed" in own.content.decode()
    assert school.letter_resources in own.content.decode()
    assert "Show the letter as signed" not in theirs.content.decode()
    assert school.letter_resources not in theirs.content.decode()
    assert _get(mentor, "institution_log", *args).status_code == 404
    link = reverse("regional:institution_log", args=args)
    assert link in _get(admin, "institution", *args).content.decode()


def test_a_site_admin_adds_a_region_on_its_page_and_nobody_else_finds_it():
    admin = _admin()
    client = Client()
    data = {
        "listed_as": "slovakia",
        "leagues": ["junior-soccer"],
        "chair_email": "chair@example.org",
        "chair_branch": "junior",
    }
    assert _get(UserFactory(), "add").status_code == 403
    client.force_login(admin)

    refused = client.post(reverse("regional:add"), {**data, "chair_branch": "major"})
    assert refused.status_code == 200
    assert "The region runs no Major league." in refused.content.decode()
    assert not Region.objects.filter(listed_as="slovakia").exists()

    added = client.post(reverse("regional:add"), data)

    region = Region.objects.get(listed_as="slovakia")
    assert added.status_code == 302
    assert added.url == reverse("regional:region", args=[region.slug])
