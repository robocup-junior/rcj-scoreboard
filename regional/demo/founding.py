"""The invented regions and the people in them."""

from django.utils import timezone

from core import regions as listed_regions
from regional import leagues, log, profiles
from regional.demo import COAST, HILLS, SLOVAKIA, VALLEY, YOU, Demo, user
from regional.demo.institutions import invitation_row
from regional.models import Invitation, Member, Region, Seat

# (email, name, affiliation, bio, founder)
PEOPLE = (
    (
        YOU,
        "Ada Lindqvist",
        "Lantern Coast Technical School",
        "Physics teacher. Has taken Rescue teams to four national tournaments abroad.",
        True,
    ),
    (
        "ben@example.org",
        "Ben Okafor",
        "Pier Street Robotics Club",
        "Runs the club's soccer evenings; refereed at two European opens.",
        True,
    ),
    (
        "cleo@example.org",
        "Cleo Marchetti",
        "Saltmarsh University",
        "Outreach coordinator at the faculty of engineering.",
        True,
    ),
    ("dara@example.org", "Dara Nilsen", "Pier Street Robotics Club", "", False),
    ("ilse@example.org", "Ilse Brandt", "Lantern Coast Technical School", "", False),
    ("tomas@example.org", "Tomas Reyes", "Saltmarsh University", "", False),
    ("hana@example.org", "Hana Sato", "Saltmarsh University", "Leads the Small Size lab.", False),
    ("omar@example.org", "Omar Haddad", "Saltmarsh University", "", False),
    ("lena@example.org", "Lena Vogt", "Saltmarsh University", "", False),
)


def _region(founder, **values) -> Region:
    return Region.objects.create(
        created_by=founder,
        previous_contact="Teams from here have entered the neighboring super-regional "
        "tournament since 2023; two of us have refereed there.",
        organizational_affiliation="An informal working group of one school, one club and "
        "one university. No legal body yet.",
        institutional_support="The school offers its sports hall for a yearly tournament; "
        "the university prints and lends fields.",
        participants="About 14 teams in three Junior leagues, some 60 students.",
        **values,
    )


def _member(region, email, name, affiliation, bio="", founder=Member.Founder.NO) -> Member:
    """The person's part in ``region``, with the name on the account and its profile."""
    account = user(email)
    first_name, _, last_name = name.partition(" ")
    profiles.save_person(
        account,
        {
            "first_name": first_name,
            "last_name": last_name,
            "affiliation": affiliation,
            "bio": bio,
            "contact": "",
        },
    )
    return Member.objects.create(region=region, user=account, founder=founder)


def build(demo: Demo) -> None:
    for founder, area in (
        (YOU, _coast),
        ("gus@example.org", _valley),
        ("noor@example.org", _hills),
    ):
        with log.acting(user(founder)):
            area(demo)
    with log.acting(demo.admin):
        _slovakia(demo)


def _coast(demo: Demo) -> None:
    # Founding until the institutions are there: a site admin then overrules the check
    # (regional.demo.institutions).
    region = _region(
        user(YOU),
        name="Lantern Coast",
        slug=COAST,
        listed_as=COAST,
        countries=["DK", "SE"],
        leagues=["junior-soccer", "junior-rescue", "junior-onstage", "major-soccer-ssl"],
        motivation="Every team here travels a day to reach a qualifying tournament. A region "
        "of our own would let schools without a travel budget take part.",
    )
    for email, name, affiliation, bio, is_founder in PEOPLE:
        demo.members[email] = _member(
            region,
            email,
            name,
            affiliation,
            bio,
            Member.Founder.YES if is_founder else Member.Founder.NO,
        )
    demo.coast = region


def _slovakia(demo: Demo) -> None:
    """As ``regional.existing.add_region`` leaves a region, with its invitations written by
    hand: the command has no site address to put into a mail."""
    entry = listed_regions.REGIONS[SLOVAKIA]
    region = Region.objects.create(
        name=entry.name,
        slug=SLOVAKIA,
        countries=list(entry.country_codes),
        leagues=["junior-soccer", "junior-rescue", "major-soccer-ssl"],
        listed_as=entry.slug,
        state=Region.State.ACCREDITED,
        added_with_committee=True,
        created_by=demo.admin,
        reviewed_by=demo.admin,
        reviewed_at=timezone.now(),
    )
    for email, role, branch in (
        ("chair@example.org", Seat.Role.CHAIR, leagues.JUNIOR),
        ("grace@example.org", Seat.Role.MEMBER, leagues.MAJOR),
    ):
        invitation_row(
            region,
            demo.admin,
            email,
            Invitation.Kind.BOARD_SEAT,
            role=role,
            branch=branch,
            starts_on=timezone.localdate(),
        )


def _valley(demo: Demo) -> None:
    founder = user("gus@example.org")
    region = _region(
        founder,
        name="Marble Valley",
        slug=VALLEY,
        countries=["SI"],
        leagues=["junior-soccer"],
        motivation="Three schools here started Soccer teams this year.",
    )
    _member(
        region,
        founder.email,
        "Gus Petek",
        "Marble Valley Grammar School",
        founder=Member.Founder.YES,
    )
    _member(
        region,
        "vera@example.org",
        "Vera Kolar",
        "Quarry Road Makers",
        "Started the makers' robotics afternoon in 2025.",
        Member.Founder.ASKED,
    )
    demo.valley = region


def _hills(demo: Demo) -> None:
    founder = user("noor@example.org")
    region = _region(
        founder,
        name="Amber Hills",
        slug=HILLS,
        countries=["AT"],
        leagues=["junior-soccer", "junior-rescue"],
        motivation="Teams here travel six hours to the nearest tournament.",
        listed_as=HILLS,
    )
    _member(
        region,
        founder.email,
        "Noor Amari",
        "Amber Hills Grammar School",
        founder=Member.Founder.YES,
    )
    _member(
        region,
        "lior@example.org",
        "Lior Ben-David",
        "Amber Hills Grammar School",
        founder=Member.Founder.YES,
    )
    demo.hills = region
