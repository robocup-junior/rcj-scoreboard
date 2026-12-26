"""Invented regions for trying the founding path and a secret vote by hand.

``Lantern Coast`` is let in: institutions, teams, a counted election, one whose result does not
stand because a key was replaced while ballots came in, and one that is being voted on.
``Marble Valley`` is still being founded. Rows are written through the functions the pages use.

The invented voters' ballots are signed here, in Python, so the count check in the browser
verifies signatures made by the other implementation. Their keys are derived from the
election's public name: fine for invented voters, and the reason this refuses to run with DEBUG
off. ``--vote`` lets them vote in whatever is open, after you have cast your own ballot in a
browser.
"""

import datetime
import hashlib
import json

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core.models import User
from regional import electorate, founding, leagues
from regional.ballot import lsag, ristretto, service
from regional.models import Election, Institution, Member, Region, Seat, StandInTeam

COAST = "lantern-coast"
VALLEY = "marble-valley"
ADMIN = "admin@example.org"
#: The account to sign in with: a founder of Lantern Coast and the mentor of a Rescue team.
YOU = "ada@example.org"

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

# (name, kind, account)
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


def issued_keys(election: Election, slot: electorate.Slot) -> int:
    return election.roll.filter(user_id=slot.user_id, team=slot.team).count()


def demo_secret(election: Election, slot: electorate.Slot, number: int) -> int:
    """An invented voter's ``number``-th key for this election (counted from 0). Anyone can
    work it out; that is the point."""
    # A board member's slot is "me" for everyone, so the voter is part of the name too.
    name = f"demo/{election.uid}/{slot.user_id}/{slot.key}/{number}"
    digest = hashlib.sha512(name.encode()).digest()
    return 1 + int.from_bytes(digest, "little") % (ristretto.ORDER - 1)


class Command(BaseCommand):
    help = "Invented regions for trying the founding path and a vote (DEBUG only)."

    def add_arguments(self, parser):
        parser.add_argument("--reset", action="store_true", help="Delete the two regions first.")
        parser.add_argument(
            "--vote",
            action="store_true",
            help="Let the invented voters vote in the open elections of Lantern Coast.",
        )

    def handle(self, *args, reset, vote, **options):
        if not settings.DEBUG:
            raise CommandError("The invented voters' keys are guessable: DEBUG only.")
        self.secrets = {}
        with transaction.atomic():
            if reset:
                # The rolls first: a roll entry protects the team it stands for.
                Election.objects.filter(region__slug__in=(COAST, VALLEY)).delete()
                Region.objects.filter(slug__in=(COAST, VALLEY)).delete()
            if vote:
                self._vote()
            elif Region.objects.filter(slug=COAST).exists():
                raise CommandError("The regions are there already. --reset builds them again.")
            else:
                self._seed()

    # -- helpers ---------------------------------------------------------------------------

    def _user(self, email):
        user, _ = User.objects.get_or_create(email=email)
        return user

    def _enter(self, election, slot, *, replace=False):
        """Put an invented voter's key on the roll and remember the secret half."""
        user = User.objects.get(pk=slot.user_id)
        secret = demo_secret(election, slot, issued_keys(election, slot))
        key = lsag.public_key(secret).hex()
        service.enter_key(election, user, slot.key, key, replace=replace)
        self.secrets[election.pk, slot.key] = secret
        return secret

    def _cast(self, election, secret, option):
        """Sign a ballot as the key ``secret`` and hand it in the way a browser would."""
        entries = list(election.roll.all())
        head = entries[-1].seq
        ring = service.ring_at(entries, head)
        uid = str(election.uid)
        signature = lsag.sign(
            ring,
            lsag.ballot_message(uid, option.pk, head),
            lsag.election_base(uid),
            secret,
            ring.index(lsag.public_key(secret)),
        )
        body = {"election": uid, "option": option.pk, "roll": head, **signature.as_hex()}
        service.cast(election, json.dumps(body).encode())

    def _region(self, founder, **values):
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

    # -- building --------------------------------------------------------------------------

    def _seed(self):
        if not User.objects.filter(email=ADMIN).exists():
            User.objects.create(email=ADMIN, is_superuser=True, is_staff=True)
        admin = User.objects.get(email=ADMIN)
        coast = self._coast(admin)
        self._soccer(coast)
        self._onstage(coast)
        rescue = self._rescue(coast)
        self._valley()
        self.stdout.write(
            "Built Lantern Coast (let in) and Marble Valley (being founded).\n"
            f"Sign in as {YOU} (founder, mentor of a Rescue team) or {ADMIN} (site admin):\n"
            "request a link on /accounts/login/ and read it from the server's output.\n"
            f"Vote at /regions/{COAST}/elections/{rescue.pk}/, then run this command with\n"
            "--vote to let the invented voters cast theirs, and close the election."
        )

    def _coast(self, admin):
        founder = self._user(YOU)
        region = self._region(
            founder,
            name="Lantern Coast",
            slug=COAST,
            countries=["DK", "SE"],
            leagues=["junior-soccer", "junior-rescue", "junior-onstage", "major-soccer-ssl"],
            motivation="Every team here travels a day to reach a qualifying tournament. A region "
            "of our own would let schools without a travel budget take part.",
            state=Region.State.ADMITTED,
            reviewed_by=admin,
            reviewed_at=timezone.now(),
            review_note="Three institutions with letters; the people are known from tournaments.",
        )
        self.members = {}
        for email, name, affiliation, bio, is_founder in PEOPLE:
            self.members[email] = Member.objects.create(
                region=region,
                user=self._user(email),
                name=name,
                affiliation=affiliation,
                bio=bio,
                founder=Member.Founder.YES if is_founder else Member.Founder.NO,
            )
        institutions = {}
        for name, kind, account in INSTITUTIONS:
            institution = Institution.objects.create(
                region=region,
                name=name,
                kind=kind,
                country="DK",
                account=self._user(account),
                letter_leagues=["junior-soccer", "junior-rescue", "junior-onstage"],
                letter_resources="A hall for two days a year, and two staff members as mentors.",
                letter_roadmap="A regional tournament every spring from 2027.",
                letter_signed_name=f"Head of {name}",
            )
            founding.sign_letter(institution, institution.account)
            founding.confirm_institution(institution, admin)
            institutions[name] = institution
        Institution.objects.create(
            region=region,
            name="Tidewater Makers",
            kind=Institution.Kind.CLUB,
            country="SE",
            account=self._user("hello@tidewater.example.org"),
        )
        for league, name, institution, mentor in TEAMS:
            team = StandInTeam.objects.create(
                region=region,
                institution=institutions[institution],
                name=name,
                league=league,
                mentor=self._user(mentor),
            )
            founding.confirm_team(team, team.institution.account)
        StandInTeam.objects.create(
            region=region,
            institution=institutions["Saltmarsh University"],
            name="Driftwood",
            league="junior-rescue",
            mentor=self._user("r3@example.org"),
        )
        today = timezone.localdate()
        for email, role, league in (
            ("hana@example.org", Seat.Role.LEAGUE_REP, "major-soccer-ssl"),
            ("omar@example.org", Seat.Role.MEMBER, ""),
        ):
            Seat.objects.create(
                region=region,
                member=self.members[email],
                role=role,
                branch=leagues.MAJOR,
                league=league,
                starts_on=today - datetime.timedelta(days=20),
                ends_on=today + datetime.timedelta(days=710),
                by_hand=True,
            )
        return region

    def _election(self, region, league, candidates):
        election = service.call_election(
            region, kind=Election.Kind.LEAGUE_REP, user=region.created_by, league=league
        )
        options = [
            service.stand(election, self.members[email], statement)
            for email, statement in candidates
        ]
        service.open_voting(election)
        return election, options

    def _soccer(self, region):
        """Five teams, one key replaced before any ballot came in: the result stands."""
        election, (ben, dara) = self._election(
            region,
            "junior-soccer",
            (
                ("ben@example.org", "I want one tournament a year that every school can reach."),
                ("dara@example.org", "More referees from our own teams."),
            ),
        )
        slots = electorate.slots(election)
        for slot in slots:
            self._enter(election, slot)
        secrets = [self._enter(election, slots[0], replace=True)]
        secrets += [self.secrets[election.pk, slot.key] for slot in slots[1:4]]
        for secret, option in zip(secrets, (ben, ben, dara, ben), strict=True):
            self._cast(election, secret, option)
        service.close(election)

    def _onstage(self, region):
        """Three teams, one key replaced after ballots came in: the lead of one is not enough."""
        election, (ilse, tomas) = self._election(
            region,
            "junior-onstage",
            (
                ("ilse@example.org", "A stage day together with the Soccer and Rescue teams."),
                ("tomas@example.org", "Shared technical checks with the neighboring regions."),
            ),
        )
        slots = electorate.slots(election)
        secrets = [self._enter(election, slot) for slot in slots]
        self._cast(election, secrets[0], ilse)
        self._cast(election, secrets[1], tomas)
        self._cast(election, self._enter(election, slots[2], replace=True), ilse)
        service.close(election)

    def _rescue(self, region):
        """Being voted on: the two invented mentors have keys, yours is made in your browser."""
        election, _options = self._election(
            region,
            "junior-rescue",
            (
                ("ilse@example.org", "Line and Maze fields that schools can borrow."),
                ("tomas@example.org", "A training day for new mentors every autumn."),
            ),
        )
        you = User.objects.get(email=YOU)
        for slot in electorate.slots(election):
            if slot.user_id != you.pk:
                self._enter(election, slot)
        return election

    def _valley(self):
        founder = self._user("gus@example.org")
        region = self._region(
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
            user=self._user("vera@example.org"),
            name="Vera Kolar",
            affiliation="Quarry Road Makers",
            bio="Started the makers' robotics afternoon in 2025.",
            founder=Member.Founder.ASKED,
        )
        school = Institution.objects.create(
            region=region,
            name="Marble Valley Grammar School",
            country="SI",
            account=self._user("office@mvgs.example.org"),
            letter_leagues=["junior-soccer"],
            letter_resources="A classroom two afternoons a week.",
            letter_roadmap="A friendly tournament with the neighboring schools in 2027.",
            letter_signed_name="Head of school",
        )
        founding.sign_letter(school, school.account)
        StandInTeam.objects.create(
            region=region,
            institution=school,
            name="Stonecutters",
            league="junior-soccer",
            mentor=founder,
        )

    # -- voting ----------------------------------------------------------------------------

    def _vote(self):
        """Every invented voter without a ballot casts one in each open election."""
        elections = Election.objects.filter(region__slug=COAST, state=Election.State.VOTING)
        cast = 0
        for election in elections:
            options = list(election.options.all())
            base = lsag.election_base(str(election.uid))
            # Every key goes on the roll before the first ballot, as a ballot needs company.
            voters = []
            for number, slot in enumerate(electorate.slots(election)):
                if User.objects.get(pk=slot.user_id).email == YOU:
                    continue
                entry = service.entry_of(election, slot)
                if entry is None:
                    voters.append((number, slot, self._enter(election, slot)))
                else:
                    secret = demo_secret(election, slot, issued_keys(election, slot) - 1)
                    if lsag.public_key(secret).hex() == entry.public_key:
                        voters.append((number, slot, secret))
                    # else a key made in a browser: not ours to vote with
            for number, slot, secret in voters:
                if service.is_counted(election, lsag.key_tag(secret, base).hex()):
                    continue
                if election.kind == Election.Kind.MOTION:
                    option = options[number % 3 == 2]  # two in three say Yes, the third No
                else:
                    option = options[number % len(options)]
                try:
                    self._cast(election, secret, option)
                except service.Refused as refusal:
                    self.stdout.write(f"{election.title}: {slot.name}: {refusal.message}")
                else:
                    cast += 1
        self.stdout.write(f"{cast} ballots cast by invented voters.")
