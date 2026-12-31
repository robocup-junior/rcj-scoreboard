"""The two invented regions and the people in them."""

from django.utils import timezone

from regional.demo import COAST, VALLEY, YOU, Demo, user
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


def build(demo: Demo) -> None:
    _coast(demo)
    _valley(demo)


def _coast(demo: Demo) -> None:
    region = _region(
        user(YOU),
        name="Lantern Coast",
        slug=COAST,
        countries=["DK", "SE"],
        leagues=["junior-soccer", "junior-rescue", "junior-onstage", "major-soccer-ssl"],
        motivation="Every team here travels a day to reach a qualifying tournament. A region "
        "of our own would let schools without a travel budget take part.",
        state=Region.State.ADMITTED,
        reviewed_by=demo.admin,
        reviewed_at=timezone.now(),
        review_note="Three institutions with letters; the people are known from tournaments.",
    )
    for email, name, affiliation, bio, is_founder in PEOPLE:
        demo.members[email] = Member.objects.create(
            region=region,
            user=user(email),
            name=name,
            affiliation=affiliation,
            bio=bio,
            founder=Member.Founder.YES if is_founder else Member.Founder.NO,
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
    Member.objects.create(
        region=region,
        user=founder,
        name="Gus Petek",
        affiliation="Marble Valley Grammar School",
        founder=Member.Founder.YES,
    )
    Member.objects.create(
        region=region,
        user=user("vera@example.org"),
        name="Vera Kolar",
        affiliation="Quarry Road Makers",
        bio="Started the makers' robotics afternoon in 2025.",
        founder=Member.Founder.ASKED,
    )
    demo.valley = region
