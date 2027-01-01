"""The invented regions and the people in them."""

from django.utils import timezone

from regional import profiles
from regional.demo import COAST, HILLS, VALLEY, YOU, Demo, user
from regional.models import Member, Region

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
    _coast(demo)
    _valley(demo)
    _hills(demo)


def _coast(demo: Demo) -> None:
    region = _region(
        user(YOU),
        name="Lantern Coast",
        slug=COAST,
        listed_as=COAST,
        countries=["DK", "SE"],
        leagues=["junior-soccer", "junior-rescue", "junior-onstage", "major-soccer-ssl"],
        motivation="Every team here travels a day to reach a qualifying tournament. A region "
        "of our own would let schools without a travel budget take part.",
        state=Region.State.CHECKED,
        reviewed_by=demo.admin,
        reviewed_at=timezone.now(),
        review_note="Three institutions with letters; the people are known from tournaments.",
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
