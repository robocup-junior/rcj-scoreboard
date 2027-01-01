"""The institutions that back the invented regions, and their teams."""

from regional import institutions
from regional.demo import YOU, Demo, user
from regional.models import Institution, StandInTeam

# (name, kind, admin)
INSTITUTIONS = (
    ("Lantern Coast Technical School", Institution.Kind.SCHOOL, "office@lcts.example.org"),
    ("Pier Street Robotics Club", Institution.Kind.CLUB, "board@pierstreet.example.org"),
    ("Saltmarsh University", Institution.Kind.UNIVERSITY, "cleo@example.org"),
)

# (league, team, institution, mentor)
TEAMS = (
    ("junior-soccer", "Pier Pressure", "Pier Street Robotics Club", "ben@example.org"),
    ("junior-soccer", "Offside Trap", "Pier Street Robotics Club", "dara@example.org"),
    ("junior-soccer", "Lantern Strikers", "Lantern Coast Technical School", "s1@example.org"),
    ("junior-soccer", "Saltmarsh Eleven", "Saltmarsh University", "s2@example.org"),
    ("junior-soccer", "Breakwater", "Lantern Coast Technical School", "s3@example.org"),
    ("junior-rescue", "Harbor Line", "Lantern Coast Technical School", YOU),
    ("junior-rescue", "Low Tide", "Pier Street Robotics Club", "r1@example.org"),
    ("junior-rescue", "Sandbank", "Saltmarsh University", "r2@example.org"),
    ("junior-onstage", "Foghorns", "Pier Street Robotics Club", "o1@example.org"),
    ("junior-onstage", "Lighthouse Keepers", "Lantern Coast Technical School", "o2@example.org"),
    ("junior-onstage", "Gull Choir", "Saltmarsh University", "o3@example.org"),
)


def build(demo: Demo) -> None:
    _coast(demo)
    _valley(demo)
    _hills(demo)


def _coast(demo: Demo) -> None:
    region = demo.coast
    for name, kind, admin in INSTITUTIONS:
        institution = Institution.objects.create(
            region=region,
            name=name,
            kind=kind,
            country="DK",
            letter_leagues=["junior-soccer", "junior-rescue", "junior-onstage"],
            letter_resources="A hall for two days a year, and two staff members as mentors.",
            letter_roadmap="A regional tournament every spring from 2027.",
            letter_signed_name=f"Head of {name}",
        )
        institutions.add_admin(institution, user(admin))
        institutions.sign_letter(institution, user(admin))
        institutions.confirm_institution(institution, demo.admin)
        demo.institutions[name] = institution
    makers = Institution.objects.create(
        region=region, name="Tidewater Makers", kind=Institution.Kind.CLUB, country="SE"
    )
    institutions.add_admin(makers, user("hello@tidewater.example.org"))
    for league, name, institution, mentor in TEAMS:
        team = StandInTeam.objects.create(
            region=region,
            institution=demo.institutions[institution],
            name=name,
            league=league,
            mentor=user(mentor),
        )
        institutions.confirm_team(team, institutions.admins_of(team.institution)[0])
    StandInTeam.objects.create(
        region=region,
        institution=demo.institutions["Saltmarsh University"],
        name="Driftwood",
        league="junior-rescue",
        mentor=user("r3@example.org"),
    )


def _valley(demo: Demo) -> None:
    region = demo.valley
    school = Institution.objects.create(
        region=region,
        name="Marble Valley Grammar School",
        country="SI",
        letter_leagues=["junior-soccer"],
        letter_resources="A classroom two afternoons a week.",
        letter_roadmap="A friendly tournament with the neighboring schools in 2027.",
        letter_signed_name="Head of school",
    )
    office = user("office@mvgs.example.org")
    institutions.add_admin(school, office)
    institutions.sign_letter(school, office)
    StandInTeam.objects.create(
        region=region,
        institution=school,
        name="Stonecutters",
        league="junior-soccer",
        mentor=region.created_by,
    )


def _hills(demo: Demo) -> None:
    region = demo.hills
    school = Institution.objects.create(
        region=region,
        name="Amber Hills Grammar School",
        country="AT",
        letter_leagues=["junior-soccer", "junior-rescue"],
        letter_resources="The school's hall for a tournament each spring.",
        letter_roadmap="A first regional tournament in spring 2027.",
        letter_signed_name="Head of school",
    )
    noor = user("noor@example.org")
    institutions.add_admin(school, noor)
    institutions.sign_letter(school, noor)
    institutions.confirm_institution(school, demo.admin)
    team = StandInTeam.objects.create(
        region=region,
        institution=school,
        name="Amber Sparks",
        league="junior-soccer",
        mentor=user("mina@example.org"),
    )
    institutions.confirm_team(team, noor)
