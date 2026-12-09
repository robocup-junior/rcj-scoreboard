"""Seed a local database with demo data for trying the onboarding flow (#221) by hand.

Development only: every demo account gets the same known password, so the command
refuses to run unless DEBUG is on. Safe to re-run; it rebuilds its own rows.
"""

import datetime

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone

from core.archive import TournamentArchived, lock_tournament
from core.calendar.hours import tournament_days
from core.models import (
    Field,
    JoinLink,
    League,
    OrganizerRequest,
    Team,
    Tournament,
    TournamentMembership,
    User,
)
from core.people.availability import save_days
from core.people.models import Person
from core.people.service import grant_permission, referee_by_name, set_account
from core.regions import region_for_country
from soccer.models import RefereeLeagueEligibility

PASSWORD = "demo-pass-221"
SLUG_A = "rcj-demo-open-2026"
SLUG_B = "setup-in-progress-cup"

# (email, first name, last name, what the account is for)
USERS = [
    ("test@example.com", "Demo", "Host", "superuser, host of both tournaments"),
    ("editor@example.com", "Eddie", "Santos", "editor of the Demo Open"),
    ("ref@example.com", "Rita", "Ferreira", "referee in the Demo Open"),
    ("vol1@example.com", "Vera", "Lopes", "pending volunteer request"),
    ("vol2@example.com", "Marco", "Rossi", "pending volunteer request"),
    ("vol3@example.com", "Dana", "Novak", "denied volunteer request"),
    ("org@example.com", "Olga", "Martins", "pending organizer request"),
    ("guest@example.com", "Gil", "Costa", "no memberships: try joining and volunteering"),
]

TEAMS = {
    "OPEN": [
        ("Lisbon Lions", "PT"),
        ("Porto Pythons", "PT"),
        ("Bavaria Bots", "DE"),
        ("Catalonia Kickers", "ES"),
        ("Flanders Falcons", "BE"),
        ("Tuscany Titans", "IT"),
        ("Wessex Wolves", "GB"),
        ("Silesia Strikers", "PL"),
        ("Brabant Blitz", "NL"),
        ("Tyrol Thunder", "AT"),
    ],
    "LW": [
        ("Algarve Arrows", "PT"),
        ("Madeira Magnets", "PT"),
        ("Andalusia Ants", "ES"),
        ("Normandy Nanobots", "FR"),
        ("Saxony Sparks", "DE"),
        ("Lombardy Lightning", "IT"),
        ("Zealand Zebras", "DK"),
        ("Bohemia Bolts", "CZ"),
    ],
}


def _user(email, first, last, *, superuser=False):
    u = User.objects.filter(email__iexact=email).first() or User(email=email)
    u.first_name, u.last_name = first, last
    u.is_active = True
    u.is_superuser = superuser
    # Staff (with no permissions) only so /admin/login/ accepts the password; the app
    # itself checks is_superuser, never is_staff.
    u.is_staff = True
    u.set_password(PASSWORD)
    u.save()
    return u


class Command(BaseCommand):
    help = "Fill a local (DEBUG) database with onboarding demo tournaments and accounts for #221."

    def handle(self, *args, **options):
        if not settings.DEBUG:
            raise CommandError(
                "seed_onboarding_demo sets known passwords; it only runs with DEBUG on."
            )
        with transaction.atomic():
            existing = Tournament.objects.filter(slug__in=[SLUG_A, SLUG_B]).order_by("pk")
            for tournament in existing:
                try:
                    lock_tournament(tournament.pk)
                except TournamentArchived as exc:
                    raise CommandError(
                        f"Demo tournament {tournament.slug!r} is archived and read-only; "
                        "unarchive it first."
                    ) from exc
            a, b = self._seed(timezone.localdate())
        self._report(a, b)

    def _seed(self, today):
        users = {
            email: _user(email, first, last, superuser=email == "test@example.com")
            for email, first, last, _ in USERS
        }
        host = users["test@example.com"]
        region = "portugal"

        Tournament.objects.filter(slug__in=[SLUG_A, SLUG_B]).delete()
        OrganizerRequest.objects.filter(requester=users["org@example.com"]).delete()

        # Tournament A: set up, public, recruiting referees.
        start = today + datetime.timedelta(days=3)
        a = Tournament.objects.create(
            name="RoboCup Junior Demo Open 2026",
            slug=SLUG_A,
            region=region,
            start_date=start,
            end_date=start + datetime.timedelta(days=2),
            timezone="Europe/Lisbon",
            is_public=True,
            description="Three days of RoboCupJunior Soccer in Lisbon. Demo data for #221.",
            day_starts_at=datetime.time(9),
            day_ends_at=datetime.time(17),
            show_join_link_to_members=True,
            accept_volunteer_requests=True,
        )
        Role = TournamentMembership.Role
        TournamentMembership.objects.create(user=host, tournament=a, role=Role.HOST)
        # What a former editor became: the soccer results desk, which is the Soccer committee.
        grant_permission(users["editor@example.com"], a, "soccer.committee")

        # Catalog leagues, created the way the league picker does it.
        open_ = League.objects.create(tournament=a, name="Soccer Open", abbrev="OPEN", order=1)
        lw = League.objects.create(
            tournament=a,
            name="Soccer Lightweight",
            abbrev="LW",
            order=2,
            day_starts_at=datetime.time(10),
            day_ends_at=datetime.time(16),
        )
        leagues = {"OPEN": open_, "LW": lw}

        # Two fields per league.
        for league, numbers in ((open_, (1, 2)), (lw, (3, 4))):
            for n in numbers:
                field = Field.objects.create(tournament=a, name=f"Field {n}", short_name=f"F{n}")
                field.leagues.add(league)

        for abbrev, rows in TEAMS.items():
            # One save() each, so every row reaches the change log.
            for i, (name, country) in enumerate(rows, start=1):
                team_region = region_for_country(country)
                Team.objects.create(
                    league=leagues[abbrev],
                    name=name,
                    regions=[team_region] if team_region else [],
                    start_number=i,
                )

        def referee(first, last, chosen, *, account=None):
            r = referee_by_name(a, first, last)
            if account:
                set_account(r.person, account)
                r.person.email = account.email
                r.person.save(update_fields=["email"])
            for lg in chosen:
                RefereeLeagueEligibility.objects.get_or_create(referee=r, league=lg)
            hours = [lg.time_window() for lg in chosen if lg.time_window()]
            span = (
                (min(w.starts_at for w in hours), max(w.ends_at for w in hours)) if hours else None
            )
            save_days(r.person, {day: span for day in tournament_days(a)})

        referee("Rita", "Ferreira", [open_, lw], account=users["ref@example.com"])
        referee("Jonas", "Weber", [open_])
        referee("Ana", "Silva", [lw])
        referee("Pieter", "de Vries", [open_, lw])

        self.join_link = JoinLink.create_for(a, label="Referees")

        def volunteer(email, chosen, note, status=Person.Status.APPLIED):
            u = users[email]
            decided = status != Person.Status.APPLIED
            person = Person(
                tournament=a,
                user=u,
                first_name=u.first_name,
                last_name=u.last_name,
                email=u.email,
                application_note=note,
                status=status,
                applied_at=timezone.now(),
                decided_by=host if decided else None,
                decided_at=timezone.now() if decided else None,
            )
            person.set_referee_wishes(chosen)
            person.save()

        volunteer("vol1@example.com", [open_], "Refereed Soccer Open at the 2025 Portuguese Open.")
        volunteer(
            "vol2@example.com",
            [lw, open_],
            "First time, happy to help wherever needed. Free all three days.",
        )
        volunteer(
            "vol3@example.com",
            [lw],
            "Can only help on the last afternoon.",
            Person.Status.DECLINED,
        )

        # Tournament B: freshly created, nothing set up yet.
        b_start = today + datetime.timedelta(days=38)
        b = Tournament.objects.create(
            name="Setup-in-progress Cup",
            slug=SLUG_B,
            region=region,
            start_date=b_start,
            end_date=b_start + datetime.timedelta(days=1),
            timezone="Europe/Lisbon",
            is_public=False,
            description="A tournament that still needs its leagues, fields and teams.",
        )
        TournamentMembership.objects.create(user=host, tournament=b, role=Role.HOST)

        # An organizer request waiting for a site or region admin.
        req_start = today + datetime.timedelta(days=120)
        OrganizerRequest.objects.create(
            requester=users["org@example.com"],
            region=region,
            name="Porto Regional Open 2027",
            slug="porto-regional-open-2027",
            start_date=req_start,
            end_date=req_start + datetime.timedelta(days=1),
            timezone="Europe/Lisbon",
            description="Regional qualifier for Soccer and Rescue teams from northern Portugal.",
            message="I coordinate the robotics club at a Porto school; the sports hall is booked.",
        )
        return a, b

    def _report(self, a, b):
        w = self.stdout.write
        w(self.style.SUCCESS(f"Seeded {a.name} (/t/{a.slug}/) and {b.name} (/t/{b.slug}/)."))
        w(f"Join code: {self.join_link.code}  (/join/{self.join_link.code}/)")
        w(f"Log in at /admin/login/ with any of these; the password is {PASSWORD}:")
        for email, _, _, purpose in USERS:
            w(f"  {email:<20} {purpose}")
