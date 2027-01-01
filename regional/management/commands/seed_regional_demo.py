"""Invented regions for trying the founding path and a secret vote by hand.

``regional.demo`` builds them: ``Lantern Coast``, checked and with three votes, and
``Marble Valley`` and ``Amber Hills``, still being founded, and ``Slovakia``, added with its
committee. The invented voters' keys can be worked out by anyone,
which is why this refuses to run with DEBUG off. ``--vote`` lets them vote in whatever is open,
after you have cast your own ballot in a browser.
"""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import User
from regional.demo import (
    ADMIN,
    COAST,
    HILLS,
    SLOVAKIA,
    VALLEY,
    YOU,
    Demo,
    bylaws,
    elections,
    founding,
    institutions,
)
from regional.models import Election, Region


class Command(BaseCommand):
    help = "Invented regions for trying the founding path and a vote (DEBUG only)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--reset", action="store_true", help="Delete the invented regions first."
        )
        parser.add_argument(
            "--vote",
            action="store_true",
            help="Let the invented voters vote in the open elections of Lantern Coast.",
        )

    def handle(self, *args, reset, vote, **options):
        if not settings.DEBUG:
            raise CommandError("The invented voters' keys are guessable: DEBUG only.")
        with transaction.atomic():
            if reset:
                # The rolls first: a roll entry protects the team it stands for.
                Election.objects.filter(region__slug__in=(COAST, VALLEY, HILLS)).delete()
                Region.objects.filter(slug__in=(COAST, VALLEY, HILLS, SLOVAKIA)).delete()
            if vote:
                elections.vote(self.stdout.write)
            elif Region.objects.filter(slug=COAST).exists():
                raise CommandError("The regions are there already. --reset builds them again.")
            else:
                self._seed()

    def _seed(self):
        if not User.objects.filter(email=ADMIN).exists():
            User.objects.create(email=ADMIN, is_superuser=True, is_staff=True)
        demo = Demo(admin=User.objects.get(email=ADMIN))
        for area in (founding, institutions, elections, bylaws):
            area.build(demo)
        self.stdout.write(
            "Built Lantern Coast (checked), Marble Valley and Amber Hills (being founded) and "
            "Slovakia (added with its committee).\n"
            f"Sign in as {YOU} (founder, mentor of a Rescue team) or {ADMIN} (site admin):\n"
            "Amber Hills has an institution with three admins, one nobody has claimed, "
            "and open invitations.\n"
            "request a link on /accounts/login/ and read it from the server's output.\n"
            f"Vote at /regions/{COAST}/elections/{demo.open_election.pk}/, then run this command "
            "with\n--vote to let the invented voters cast theirs, and close the election."
        )
