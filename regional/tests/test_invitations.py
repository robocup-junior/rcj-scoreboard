"""Invitations by e-mail: what is sent, the limits, who may accept, and what accepting gives."""

import contextlib
import datetime
import re

import pytest
from django.contrib.messages import get_messages
from django.core import mail
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import UserFactory
from regional import institutions, invitations, leagues
from regional.models import BylawsVersion, Invitation, Member, Seat
from regional.tests.factories import InstitutionFactory, MemberFactory, RegionFactory, SeatFactory

pytestmark = pytest.mark.django_db

MAJOR_LEAGUE = leagues.MAJOR_LEAGUES[0].key
ADMIN, SEAT = invitations.INSTITUTION_ADMIN, invitations.BOARD_SEAT
PAGE = reverse("regional:invitation")


@pytest.fixture(autouse=True)
def _site_address(settings):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example"


def _seat(**fields):
    return {
        "role": Seat.Role.MEMBER,
        "branch": leagues.MAJOR,
        "league": "",
        "starts_on": timezone.localdate(),
        **fields,
    }


def _invited(email="grace@example.org", *, region=None, by=None, seat=None):
    """A board invitation to ``email`` and the token of its link."""
    region = region or RegionFactory()
    invitation = invitations.invite(
        region, by or region.created_by, email, SEAT, seat=seat or _seat()
    )
    return invitation, _token()


def _token() -> str:
    return re.search(r"\?token=(\S+)", mail.outbox[-1].body).group(1)


def _founder(region):
    return MemberFactory(region=region, founder=Member.Founder.YES).user


def _answer(response, email):
    """What a page said after an invitation was sent, without the address it went to."""
    *_, said = [
        str(message).replace(email, "ADDRESS") for message in get_messages(response.wsgi_request)
    ]
    sent = mail.outbox[-1]
    body = re.sub(r"token=\S+", "token=TOKEN", sent.body)
    return response.status_code, response.url, said, sent.subject, body


# ---- sending ----------------------------------------------------------------------------------


@pytest.mark.parametrize("page", ["institution_invite", "seat_add"])
def test_the_page_answers_the_same_for_an_address_with_and_without_an_account(client, page):
    school = InstitutionFactory()
    region = school.region
    founder = _founder(region)
    institutions.add_admin(school, founder)
    client.force_login(founder)
    known = UserFactory(email="known@example.org")
    if page == "seat_add":
        url = reverse("regional:seat_add", args=[region.slug])
        data = {"role": Seat.Role.LEAGUE_REP, "league": MAJOR_LEAGUE, "starts_on": "2027-01-28"}
    else:
        url, data = reverse("regional:institution_invite", args=[region.slug, school.pk]), {}

    answers = [
        _answer(client.post(url, {**data, "email": email}), email)
        for email in (known.email, "unknown@example.org")
    ]

    assert answers[0] == answers[1]
    assert [sent.to for sent in mail.outbox] == [[known.email], ["unknown@example.org"]]
    assert not Seat.objects.exists()  # a seat shows only when the person has accepted
    # The mail names the region, who invites and what for, and carries the link.
    body = mail.outbox[-1].body
    what = "Representative, RoboCupSoccer Humanoid" if page == "seat_add" else school.name
    assert all(part in body for part in (region.name, founder.get_full_name(), what))
    assert f"https://scoreboard.example{PAGE}?token=" in body


def test_a_person_sends_five_invitations_a_day_over_all_regions():
    sender = UserFactory()
    for number in range(invitations.A_DAY):
        invitations.invite(RegionFactory(), sender, f"p{number}@example.org", SEAT, seat=_seat())

    with pytest.raises(invitations.Refused) as refused:
        invitations.invite(RegionFactory(), sender, "p6@example.org", SEAT, seat=_seat())

    assert str(refused.value) == invitations.LIMIT_REACHED
    assert len(mail.outbox) == invitations.A_DAY
    assert not Invitation.objects.filter(email="p6@example.org").exists()
    # Somebody else still invites, and the sender again once a day has passed. One that was
    # taken back counts: its mail went out.
    invitations.invite(RegionFactory(), UserFactory(), "p6@example.org", SEAT, seat=_seat())
    oldest = Invitation.objects.filter(invited_by=sender).first()
    invitations.take_back(oldest)
    with pytest.raises(invitations.Refused):
        invitations.invite(RegionFactory(), sender, "p7@example.org", SEAT, seat=_seat())
    Invitation.objects.filter(pk=oldest.pk).update(
        created_at=timezone.now() - datetime.timedelta(hours=25)
    )
    invitations.invite(RegionFactory(), sender, "p7@example.org", SEAT, seat=_seat())


def test_the_whole_site_sends_only_so_many_invitations_an_hour(settings):
    settings.REGIONAL_INVITATIONS_PER_HOUR = 2
    for number in range(2):
        invitations.invite(
            RegionFactory(), UserFactory(), f"p{number}@example.org", SEAT, seat=_seat()
        )

    with pytest.raises(invitations.Refused) as refused:
        invitations.invite(RegionFactory(), UserFactory(), "p3@example.org", SEAT, seat=_seat())

    assert str(refused.value) == invitations.BUSY
    assert not any(char.isdigit() for char in invitations.BUSY)
    assert (len(mail.outbox), Invitation.objects.count()) == (2, 2)


@pytest.mark.parametrize(
    ("then", "sent"),
    [
        ("nothing", False),
        ("another person invites", False),
        ("the other kind", True),
        ("another region", True),
        ("taken back", True),
        ("expired", True),
    ],
)
def test_no_second_open_invitation_for_an_address_a_region_and_a_kind(then, sent):
    first, _ = _invited("Grace@Example.org")
    region, by, kind, target = first.region, first.invited_by, SEAT, {"seat": _seat()}
    if then == "another person invites":
        by = UserFactory()
    elif then == "the other kind":
        kind, target = ADMIN, {"institution": InstitutionFactory(region=region)}
    elif then == "another region":
        region = RegionFactory()
    elif then == "taken back":
        invitations.take_back(first)
    elif then == "expired":
        Invitation.objects.filter(pk=first.pk).update(
            created_at=timezone.now() - datetime.timedelta(days=15)
        )

    try:
        invitations.invite(region, by, "grace@example.org", kind, **target)
    except invitations.Refused as refused:
        assert "already open" in str(refused)

    assert (len(mail.outbox) == 2) is sent


@pytest.mark.parametrize(
    ("whole_board", "seat", "given"),
    [
        (False, {"role": Seat.Role.LEAGUE_REP, "league": MAJOR_LEAGUE}, True),
        (False, {"role": Seat.Role.CHAIR}, False),  # chairs are elected
        (False, {"branch": leagues.JUNIOR}, False),  # and so is the Junior board
        (True, {"role": Seat.Role.CHAIR, "branch": leagues.JUNIOR}, True),
        (True, {"role": Seat.Role.CHAIR}, False),  # the Major branch has a chair
    ],
)
def test_which_seats_an_invitation_gives(whole_board, seat, given):
    region = RegionFactory(added_with_committee=whole_board)
    SeatFactory(member=MemberFactory(region=region), role=Seat.Role.CHAIR, branch=leagues.MAJOR)

    with contextlib.suppress(invitations.Refused):
        invitations.invite(region, region.created_by, "a@example.org", SEAT, seat=_seat(**seat))

    assert Invitation.objects.exists() is given


# ---- the accept page --------------------------------------------------------------------------


def test_a_signed_out_visitor_sees_the_same_page_whether_or_not_the_address_has_an_account(
    client,
):
    region = RegionFactory()
    UserFactory(email="known@example.org")
    pages = []
    for email in ("known@example.org", "unknown@example.org"):
        _, token = _invited(email, region=region)
        page = client.get(PAGE, {"token": token})
        text = re.sub(r"[A-Za-z0-9]{64}", "CSRF", page.content.decode().replace(token, "TOKEN"))
        pages.append((page.status_code, text))

    assert pages[0] == pages[1]
    assert pages[0][0] == 200
    # The visitor signs in, or creates the account, with the site's own sign-in and comes back.
    assert (
        page.context["sign_in_url"]
        == f"{reverse('accounts:login')}?next=%2Fregions%2Finvitation%2F%3Ftoken%3D{token}"
    )
    assert not Seat.objects.exists()


@pytest.mark.parametrize("method", ["get", "post"])
def test_an_account_of_another_address_is_refused_and_told_nothing(client, method):
    invitation, token = _invited()
    client.force_login(UserFactory(email="mallory@example.org"))

    page = getattr(client, method)(PAGE, {"token": token})

    text = page.content.decode()
    assert page.status_code == 403
    assert invitations.NOT_YOURS in text.replace("&#x27;", "'")
    hidden = (invitation.region.name, invitation.email, invitation.invited_by.email)
    assert not any(word in text for word in hidden)
    assert not Seat.objects.exists()
    assert Invitation.objects.get().accepted_at is None


@pytest.mark.parametrize("link", ["unknown", "expired", "taken back", "accepted"])
def test_a_link_that_opens_nothing_gets_one_page_and_accepts_nothing(client, link):
    invitation, token = _invited()
    invited = UserFactory(email=invitation.email)
    client.force_login(invited)
    if link == "unknown":
        token = "x" * 43
    elif link == "expired":
        Invitation.objects.filter(pk=invitation.pk).update(
            created_at=timezone.now() - datetime.timedelta(days=invitations.KEPT_DAYS, minutes=1)
        )
    elif link == "taken back":
        invitations.take_back(invitation)
    else:
        invitations.accept(invitation, invited)
    seats = Seat.objects.count()

    pages = [client.get(PAGE, {"token": token}), client.post(PAGE, {"token": token})]

    assert [page.status_code for page in pages] == [400, 400]
    assert [page.templates[0].name for page in pages] == ["regional/invitation_invalid.html"] * 2
    assert Seat.objects.count() == seats


def test_only_a_post_of_the_invited_account_accepts_and_gives_the_seat_kept_on_the_invitation(
    client,
):
    region = RegionFactory()
    BylawsVersion.objects.create(
        region=region,
        number=1,
        settings={"rep_term_years": 1},
        text="",
        state=BylawsVersion.State.ADOPTED,
        proposed_by=region.created_by,
    )
    seat = _seat(
        role=Seat.Role.LEAGUE_REP, league=MAJOR_LEAGUE, starts_on=datetime.date(2027, 3, 1)
    )
    invitation, token = _invited("Grace@example.org", region=region, seat=seat)
    grace = UserFactory(email="grace@example.org")
    client.force_login(grace)

    opened = client.get(PAGE, {"token": token})  # what a mail scanner does: accepts nothing
    assert opened.status_code == 200
    assert not Seat.objects.exists()
    # Grace has no part in the region yet, so the page asks who she is.
    refused = client.post(PAGE, {"token": token})
    assert refused.status_code == 200
    assert not Seat.objects.exists()
    who = {
        "profile_first_name": "Grace",
        "profile_last_name": "Hopper",
        "profile_affiliation": "A university",
    }
    client.post(PAGE, {"token": token, **who})

    held = Seat.objects.get()
    assert (held.member.user, held.member.name, held.by_hand) == (grace, "Grace Hopper", True)
    assert (held.role, held.branch, held.league) == (
        Seat.Role.LEAGUE_REP,
        leagues.MAJOR,
        MAJOR_LEAGUE,
    )
    # The term the bylaws in force give a representative, from the first day kept.
    assert (held.starts_on, held.ends_on) == (datetime.date(2027, 3, 1), datetime.date(2028, 2, 29))
    invitation.refresh_from_db()
    assert (invitation.accepted_by, invitation.is_open()) == (grace, False)


def test_accepting_makes_the_person_an_admin_of_the_institution(client):
    school = InstitutionFactory(admin=None)  # unclaimed: the invitation is how it is claimed
    region = school.region
    invitations.invite(region, region.created_by, "club@example.org", ADMIN, institution=school)
    member = MemberFactory(region=region, user=UserFactory(email="club@example.org"))
    client.force_login(member.user)

    response = client.post(PAGE, {"token": _token()})

    assert response.url == reverse("regional:institution", args=[region.slug, school.pk])
    assert institutions.admins_of(school) == [member.user]
    assert school.admin_rows.get().added_by == region.created_by


def test_the_rule_on_chair_terms_is_read_when_the_invitation_is_accepted():
    region = RegionFactory(added_with_committee=True)
    member = MemberFactory(region=region)
    today = timezone.localdate()
    for first, last in ((800, 401), (400, 1)):  # two terms in a row, the second ended yesterday
        SeatFactory(
            member=member,
            role=Seat.Role.CHAIR,
            starts_on=today - datetime.timedelta(days=first),
            ends_on=today - datetime.timedelta(days=last),
        )
    # Sent without a word about the person: the sender learns nothing about the address.
    invitation, _ = _invited(
        member.user.email, region=region, seat=_seat(role=Seat.Role.CHAIR, branch=leagues.JUNIOR)
    )

    with pytest.raises(invitations.Refused) as refused:
        invitations.accept(invitation, member.user)

    assert "2 terms in a row" in str(refused.value)
    assert Seat.objects.count() == 2
    assert Invitation.objects.get().is_open()


# ---- taking back ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("who", "taken_back"),
    [
        ("the sender", True),
        ("a founder", True),
        ("an admin of the institution", True),
        ("somebody else", False),
    ],
)
def test_who_takes_an_invitation_back(client, who, taken_back):
    school = InstitutionFactory()
    region, sender = school.region, UserFactory()
    invitation = invitations.invite(region, sender, "club@example.org", ADMIN, institution=school)
    user = {
        "the sender": lambda: sender,
        "a founder": lambda: _founder(region),
        "an admin of the institution": lambda: institutions.admins_of(school)[0],
        "somebody else": UserFactory,
    }[who]()
    client.force_login(user)

    response = client.post(
        reverse("regional:invitation_take_back", args=[region.slug, invitation.pk])
    )

    assert response.status_code == (302 if taken_back else 404)
    assert (invitations.by_token(_token()) is None) is taken_back
