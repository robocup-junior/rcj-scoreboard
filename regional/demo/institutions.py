"""The institutions that back the invented regions, and their teams."""

import secrets

from django.utils import timezone

from regional import founding, institutions, invitations, leagues, log
from regional.demo import YOU, Demo, user
from regional.models import Institution, Invitation, Seat, StandInTeam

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
    _invitations(demo)


def _coast(demo: Demo) -> None:
    region = demo.coast
    for name, kind, admin in INSTITUTIONS:
        with log.acting(user(admin)):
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
        with log.acting(demo.admin):
            institutions.confirm_institution(institution, demo.admin)
        demo.institutions[name] = institution
    hello = user("hello@tidewater.example.org")
    with log.acting(hello):
        makers = Institution.objects.create(
            region=region, name="Tidewater Makers", kind=Institution.Kind.CLUB, country="SE"
        )
        institutions.add_admin(makers, hello)
    teams = []
    for league, name, institution, mentor in TEAMS:
        with log.acting(user(mentor)):
            teams.append(
                StandInTeam.objects.create(
                    region=region,
                    institution=demo.institutions[institution],
                    name=name,
                    league=league,
                    mentor=user(mentor),
                )
            )
    with log.acting(user("r3@example.org")):
        StandInTeam.objects.create(
            region=region,
            institution=demo.institutions["Saltmarsh University"],
            name="Driftwood",
            league="junior-rescue",
            mentor=user("r3@example.org"),
        )
    # The OnStage teams are confirmed after the check, so that there is something to overrule.
    _confirm([team for team in teams if team.league != "junior-onstage"])
    with log.acting(demo.admin):
        founding.decide(
            region,
            demo.admin,
            founding.OVERRULE,
            note="Three institutions with letters; the people are known from tournaments.",
            reason="The team's school confirms it after the holidays.",
        )
    _confirm([team for team in teams if team.league == "junior-onstage"])


def _confirm(teams) -> None:
    for team in teams:
        admin = institutions.admins_of(team.institution)[0]
        with log.acting(admin):
            institutions.confirm_team(team, admin)


def _valley(demo: Demo) -> None:
    region = demo.valley
    office = user("office@mvgs.example.org")
    with log.acting(office):
        school = Institution.objects.create(
            region=region,
            name="Marble Valley Grammar School",
            country="SI",
            letter_leagues=["junior-soccer"],
            letter_resources="A classroom two afternoons a week.",
            letter_roadmap="A friendly tournament with the neighboring schools in 2027.",
            letter_signed_name="Head of school",
        )
        institutions.add_admin(school, office)
        institutions.sign_letter(school, office)
    with log.acting(region.created_by):
        StandInTeam.objects.create(
            region=region,
            institution=school,
            name="Stonecutters",
            league="junior-soccer",
            mentor=region.created_by,
        )


def invitation_row(region, by, email, kind, **fields) -> Invitation:
    """An invitation written without its mail."""
    return Invitation.objects.create(
        region=region,
        email=email,
        kind=kind,
        invited_by=by,
        token_hash=invitations.token_hash(secrets.token_urlsafe(32)),
        **fields,
    )


def _hills(demo: Demo) -> None:
    region = demo.hills
    office = user("office@ahgs.example.org")
    petra = user("petra.lang@ahgs.example.org")
    noor = user("noor@example.org")
    with log.acting(office):
        school = Institution.objects.create(
            region=region,
            name="Amber Hills Grammar School",
            kind=Institution.Kind.SCHOOL,
            country="AT",
            letter_leagues=["junior-soccer"],
            letter_resources=(
                "The sports hall for two days each spring, and two teachers as mentors."
            ),
            letter_roadmap="A school tournament in 2027, a regional tournament from 2028.",
            letter_signed_name="Petra Lang, head of school",
        )
        institutions.add_admin(school, office)
        institutions.add_admin(school, petra, by=office)
    with log.acting(petra):
        institutions.sign_letter(school, petra)
    with log.acting(demo.admin):
        institutions.confirm_institution(school, demo.admin)
    with log.acting(office):
        institutions.add_admin(school, noor, by=office)
    with log.acting(petra):
        school.letter_leagues = ["junior-soccer", "junior-rescue"]
        institutions.sign_letter(school, petra)
    jo = user("jo@ahgs.example.org")
    with log.acting(jo):
        team = StandInTeam.objects.create(
            region=region,
            institution=school,
            name="Hill Strikers",
            league="junior-soccer",
            mentor=jo,
        )
    with log.acting(noor):
        institutions.confirm_team(team, noor)
    with log.acting(office):
        invitation_row(
            region,
            office,
            "t.berger@ahgs.example.org",
            Invitation.Kind.INSTITUTION_ADMIN,
            institution=school,
        )

    mina = user("mina@example.org")
    with log.acting(mina):
        club = institutions.add_unclaimed(region, "Amber Hills Robotics Club", mina)
        club.kind = Institution.Kind.CLUB
        club.save(update_fields=["kind", "updated_at"])
        StandInTeam.objects.create(
            region=region,
            institution=club,
            name="Amber Sparks",
            league="junior-soccer",
            mentor=mina,
        )
        invitation_row(
            region,
            mina,
            "club@ahrc.example.org",
            Invitation.Kind.INSTITUTION_ADMIN,
            institution=club,
        )
    lior = user("lior@example.org")
    with log.acting(lior):
        institutions.ask(club, lior, "I chair the club and run its soccer evenings.")

    ridgeway = user("office@ridgeway.example.org")
    with log.acting(ridgeway):
        college = Institution.objects.create(
            region=region,
            name="Ridgeway Technical College",
            kind=Institution.Kind.SCHOOL,
            country="AT",
        )
        institutions.add_admin(college, ridgeway)
    dana = user("dana@ridgeway.example.org")
    with log.acting(dana):
        institutions.ask(college, dana, "I teach robotics at the college.")


def _invitations(demo: Demo) -> None:
    you = user(YOU)
    with log.acting(you):
        invitation_row(
            demo.coast,
            you,
            "h.yilmaz@example.org",
            Invitation.Kind.BOARD_SEAT,
            role=Seat.Role.LEAGUE_REP,
            branch=leagues.MAJOR,
            league="major-soccer-msl",
            starts_on=timezone.localdate(),
        )
