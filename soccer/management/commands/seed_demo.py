"""Build a realistic synthetic soccer tournament for manual testing and screenshots.

Every row goes through the ORM's normal save paths (``get_or_create`` / ``create``), so
signals fire and the audit log is written exactly as it would be from the UI. Rows are
looked up by natural key first, which makes a second run a no-op.
"""

import datetime
import zoneinfo
from dataclasses import dataclass
from decimal import Decimal

from auditlog.models import LogEntry
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.audit import audit_context, created_changes, log_bulk
from core.models import (
    Field,
    League,
    Stage,
    StageEntry,
    Team,
    TeamContact,
    Tournament,
    TournamentMembership,
    User,
)
from core.models_people import Person
from core.regions import region_for_country
from soccer.fixtures import generate_fixtures
from soccer.models import (
    STAGE_TYPE_SWISS,
    FieldAvailability,
    Match,
    MatchReferee,
    Referee,
    RefereeAvailability,
    RefereeLeagueEligibility,
    RefereeTeamConflict,
    SoccerStageConfig,
)
from soccer.publishing import publish_quietly
from soccer.scheduling import autoplace_stage

DEFAULT_SLUG = "demo-open-2027"
DEMO_MARKER = {"seed_demo": True}
HOST_EMAIL = "demo-host@example.org"
START_DATE = datetime.date(2027, 4, 9)
DAYS = 3
DAY_START, DAY_END = datetime.time(9, 0), datetime.time(17, 0)
SWISS_ROUNDS = 3


@dataclass(frozen=True)
class LeagueSpec:
    name: str
    abbrev: str
    players: int  # robots per side: 2 = 2v2, 1 = 1v1
    tables: range
    teams: tuple[tuple[str, str], ...]  # (name, country)


# The code has no league catalog, so the four soccer leagues live here.
LEAGUES = (
    LeagueSpec(
        "Soccer Infrared",
        "SIR",
        2,
        range(1, 5),
        (
            ("Berlin Bolts", "DE"),
            ("Kyoto Kicks", "JP"),
            ("Lisbon Lightning", "PT"),
            ("Brno Blazers", "CZ"),
            ("Osaka Orbit", "JP"),
            ("Graz Gears", "AT"),
            ("Porto Pulse", "PT"),
        ),
    ),
    LeagueSpec(
        "Soccer Vision",
        "SV",
        2,
        range(1, 5),
        (
            ("Vienna Visionaries", "AT"),
            ("Tokyo Tigers", "JP"),
            ("Madrid Machines", "ES"),
            ("Bratislava Bots", "SK"),
            ("Munich Mavericks", "DE"),
            ("Valencia Voltage", "ES"),
        ),
    ),
    LeagueSpec(
        "Soccer Entry Standard Kit",
        "SESK",
        1,
        range(5, 9),
        (
            ("Little Lions", "GB"),
            ("Rotterdam Rollers", "NL"),
            ("Prague Pioneers", "CZ"),
            ("Milan Minis", "IT"),
            ("Kosice Kickers", "SK"),
            ("Leiden Learners", "NL"),
            ("Turin Turbos", "IT"),
            ("Bristol Bits", "GB"),
        ),
    ),
    LeagueSpec(
        "Soccer Entry Infrared",
        "SEIR",
        1,
        range(5, 9),
        (
            ("Gdansk Gliders", "PL"),
            ("Seoul Sparks", "KR"),
            ("Dublin Drivers", "IE"),
            ("Krakow Comets", "PL"),
            ("Busan Bytes", "KR"),
            ("Cork Circuits", "IE"),
        ),
    ),
)

FIRST_NAMES = ("Anna", "Jonas", "Mia", "Luca", "Emma", "Noah", "Yuki", "Sofia", "Karel", "Ines")
LAST_NAMES = ("Novak", "Meier", "Sato", "Silva", "Kovac", "Ito", "Garcia", "Weber", "Rossi", "Kim")

# (first, last, league abbrevs, availability: day indexes, active)
REFEREES = (
    ("Maria", "Alvarez", ("SIR", "SV"), (0, 1, 2), True),
    ("Tomas", "Brandt", ("SIR", "SV"), (0, 1, 2), True),
    ("Hana", "Cerny", ("SIR", "SV", "SESK"), (0, 1), True),
    ("Pavel", "Dvorak", ("SIR", "SV"), (1, 2), True),
    ("Elif", "Erdem", ("SV", "SEIR"), (0, 1, 2), True),
    ("Felix", "Fischer", ("SIR",), (0, 1, 2), True),
    ("Giulia", "Greco", ("SESK", "SEIR"), (0, 1, 2), True),
    ("Hiro", "Hayashi", ("SESK", "SEIR"), (0, 2), True),
    ("Ivana", "Ilic", ("SESK", "SEIR", "SV"), (0, 1, 2), True),
    ("Jan", "Jansen", ("SESK", "SEIR"), (1, 2), True),
    ("Kata", "Kovacs", ("SIR", "SV", "SESK", "SEIR"), (0, 1, 2), True),
    ("Liam", "Lopez", ("SIR", "SESK"), (0, 1, 2), False),  # inactive
)
# (referee last name, team name, reason)
CONFLICTS = (
    ("Alvarez", "Madrid Machines", "Coaches this team at home"),
    ("Hayashi", "Tokyo Tigers", "Relative of a team member"),
)


class Command(BaseCommand):
    help = "Create (or top up) the synthetic demo soccer tournament. Safe to re-run."

    def add_arguments(self, parser):
        parser.add_argument("--slug", default=DEFAULT_SLUG, help=f"default: {DEFAULT_SLUG}")
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Delete the demo tournament (only that slug) and rebuild it.",
        )
        parser.add_argument("--yes", action="store_true", help="Skip the --reset confirmation.")
        parser.add_argument("--force", action="store_true", help="Allow running with DEBUG off.")

    def handle(self, *args, slug, reset, yes, force, **options):
        if not settings.DEBUG and not force:
            raise CommandError(
                "Refusing to seed demo data while DEBUG is off (production?). "
                "Pass --force if you really mean it."
            )
        self.slug = slug
        existing = Tournament.objects.filter(slug=slug).first()
        if existing and existing.external_ref.get("seed_demo") is not True:
            raise CommandError(
                f"Tournament {slug!r} exists but was not created by seed_demo; leaving it alone."
            )
        if existing and existing.is_archived:
            raise CommandError(
                f"Tournament {slug!r} is archived and read-only; unarchive it first."
            )
        if reset and existing:
            if not yes and input(f"Delete tournament {slug!r} and all its data? [y/N] ") != "y":
                raise CommandError("Aborted.")
            with transaction.atomic():
                # Referee and team links are PROTECT, so clear them bottom-up first.
                MatchReferee.objects.filter(match__stage__league__tournament=existing).delete()
                Match.objects.filter(stage__league__tournament=existing).delete()
                StageEntry.objects.filter(stage__league__tournament=existing).delete()
                existing.delete()
            self.stdout.write(f"Deleted tournament {slug!r}.")

        with transaction.atomic():
            self.host = self._host()
            with audit_context(actor=self.host, additional_data=DEMO_MARKER):
                self._seed()

    # -- helpers ---------------------------------------------------------------------

    def _line(self, text):
        self.stdout.write(text)

    def _host(self):
        user, _ = User.objects.get_or_create(email=HOST_EMAIL)
        return user

    def _seed(self):
        tournament, created = Tournament.objects.get_or_create(
            slug=self.slug,
            defaults={
                "name": "Demo Open 2027",
                "region": "global",
                "start_date": START_DATE,
                "end_date": START_DATE + datetime.timedelta(days=DAYS - 1),
                "timezone": "Europe/Berlin",
                "external_ref": DEMO_MARKER,
            },
        )
        self.tournament = tournament
        self._line(
            f"{'Created' if created else 'Found'} tournament {tournament.name} ({self.slug})"
        )
        TournamentMembership.objects.get_or_create(
            user=self.host, tournament=tournament, defaults={"role": "host"}
        )
        leagues = self._leagues()
        fields = self._fields(leagues)
        self._referees(leagues)
        self._stages(leagues)
        self._line(
            f"\nHost login: {HOST_EMAIL} (no password: request a magic link on /accounts/login/ "
            "and read it from the console email backend output)."
        )
        self._line(
            f"Fields: {len(fields)}; matches: {Match.objects.filter(stage__league__tournament=tournament).count()}"
        )

    def _leagues(self):
        leagues = {}
        for order, spec in enumerate(LEAGUES, start=1):
            league, _ = League.objects.get_or_create(
                tournament=self.tournament,
                abbrev=spec.abbrev,
                defaults={
                    "name": spec.name,
                    "order": order,
                    "league_type": League.Type.SOCCER,
                    "points_win": 3,
                    "points_draw": 1,
                    "points_loss": 0,
                },
            )
            leagues[spec.abbrev] = league
            for seed, (name, country) in enumerate(spec.teams, start=1):
                team, created = Team.objects.get_or_create(
                    league=league,
                    name=name,
                    defaults={
                        "regions": [region] if (region := region_for_country(country)) else [],
                        "seed": seed,
                        "start_number": seed,
                        "members": self._members(seed, spec.players),
                    },
                )
                if created:
                    self._contacts(team, spec, seed)
            self._line(
                f"  {spec.abbrev:<5} {spec.name} ({spec.players}v{spec.players}): "
                f"{league.teams.count()} teams"
            )
        return leagues

    @staticmethod
    def _members(seed, players):
        return ", ".join(
            f"{FIRST_NAMES[(seed + i * 3) % 10]} {LAST_NAMES[(seed * 2 + i) % 10]}"
            for i in range(players)
        )

    @staticmethod
    def _contacts(team, spec, seed):
        slug = "".join(c for c in team.name.lower() if c.isalnum())
        TeamContact.objects.create(
            team=team,
            email=f"mentor.{slug}@example.org",
            name=f"{FIRST_NAMES[seed % 10]} {LAST_NAMES[(seed + 4) % 10]}",
            kind=TeamContact.Kind.MENTOR,
        )
        for extra in range(seed % 3):  # 0-2 more, so every team has 1-3 contacts
            TeamContact.objects.create(
                team=team,
                email=f"member{extra + 1}.{slug}@example.org",
                name=f"{FIRST_NAMES[(seed + extra + 5) % 10]} {LAST_NAMES[(seed + extra) % 10]}",
                kind=TeamContact.Kind.MEMBER,
            )

    def _day(self, index):
        return START_DATE + datetime.timedelta(days=index)

    def _fields(self, leagues):
        fields = []
        for n in range(1, 9):
            field, created = Field.objects.get_or_create(
                tournament=self.tournament,
                name=f"Table {n}",
                defaults={"short_name": f"T{n}"},
            )
            if created:
                abbrevs = [s.abbrev for s in LEAGUES if n in s.tables]
                field.leagues.add(*(leagues[a] for a in abbrevs))
            for day in range(DAYS):
                FieldAvailability.objects.get_or_create(
                    field=field,
                    date=self._day(day),
                    starts_at=DAY_START,
                    ends_at=DAY_END,
                )
            fields.append(field)
        self._line(
            f"  Tables 1-8 with availability {DAY_START:%H:%M}-{DAY_END:%H:%M} on {DAYS} days"
        )
        return fields

    def _referees(self, leagues):
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        for index, (first, last, abbrevs, days, active) in enumerate(REFEREES):
            # The first few referees count as experienced (3.0 and up), the rest step down.
            level = max(Decimal("1.0"), Decimal("4.5") - Decimal("0.5") * index)
            ref = Referee.objects.filter(
                tournament=self.tournament, person__first_name=first, person__last_name=last
            ).first()
            if ref is None:
                person = Person.objects.create(
                    tournament=self.tournament, first_name=first, last_name=last
                )
                ref = Referee.objects.create(
                    tournament=self.tournament,
                    person=person,
                    active=active,
                    experience_level=level,
                )
            for abbrev in abbrevs:
                RefereeLeagueEligibility.objects.get_or_create(referee=ref, league=leagues[abbrev])
            for day in days:
                starts = datetime.datetime.combine(self._day(day), DAY_START, tzinfo=tz)
                ends = datetime.datetime.combine(self._day(day), DAY_END, tzinfo=tz)
                RefereeAvailability.objects.get_or_create(
                    referee=ref, starts_at=starts, ends_at=ends
                )
        for last, team_name, reason in CONFLICTS:
            ref = Referee.objects.get(tournament=self.tournament, person__last_name=last)
            team = Team.objects.get(league__tournament=self.tournament, name=team_name)
            RefereeTeamConflict.objects.get_or_create(
                referee=ref, team=team, defaults={"reason": reason}
            )
        self._line(
            f"  Referees: {len(REFEREES)} (1 inactive, {len(CONFLICTS)} conflicts of interest)"
        )

    def _stages(self, leagues):
        for spec in LEAGUES:
            league = leagues[spec.abbrev]
            stage, created = Stage.objects.get_or_create(
                league=league,
                order=1,
                defaults={
                    "name": "Swiss",
                    "league_app": "soccer",
                    "stage_type": STAGE_TYPE_SWISS,
                },
            )
            SoccerStageConfig.objects.get_or_create(
                stage=stage, defaults={"swiss_rounds": SWISS_ROUNDS}
            )
            if created:
                # bulk_create skips auditlog, so log the entries by hand as the stage view does.
                entries = StageEntry.objects.bulk_create(
                    StageEntry(stage=stage, team=team, seed=team.seed)
                    for team in league.teams.all()
                )
                log_bulk(
                    entries,
                    action=LogEntry.Action.CREATE,
                    actor=self.host,
                    changes_for=created_changes,
                )
            if not stage.stage_rounds.exists():
                generate_fixtures(stage, actor=self.host)
            note = self._autoplace(stage)
            publish_quietly(stage.matches.all())  # the demo is a published schedule
            self._line(
                f"  {spec.abbrev:<5} Swiss, {SWISS_ROUNDS} rounds, round 1 generated: "
                f"{stage.matches.count()} matches; {note}"
            )

    def _autoplace(self, stage):
        try:
            report = autoplace_stage(stage, mode="fill", actor=self.host)
        except ValueError as exc:
            return f"auto-place skipped ({exc})"
        return f"auto-placed {report.placed_count}, unplaced {len(report.unplaced)}"
