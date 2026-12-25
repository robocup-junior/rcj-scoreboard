"""What the commands that write demo data share."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.models import League, Tournament


class DemoCommand(BaseCommand):
    """A command that fills the tournament ``--slug`` with demo data in ``seed(tournament)``. It
    refuses to run while DEBUG is off, unless ``--force`` is given, and on an archived tournament."""

    #: The slug of the tournament the command makes itself, when it does; ``seed`` then gets
    #: ``None`` until it exists. Without one ``--slug`` must name a tournament.
    default_slug = ""
    #: The sports that get demo data.
    sports = (League.Type.SOCCER, League.Type.RESCUE)

    def add_arguments(self, parser):
        if self.default_slug:
            parser.add_argument(
                "--slug", default=self.default_slug, help=f"default: {self.default_slug}"
            )
        else:
            parser.add_argument("--slug", required=True, help="Tournament slug.")
        parser.add_argument("--force", action="store_true", help="Allow running with DEBUG off.")

    def handle(self, *args, slug, force, **options):
        if not settings.DEBUG and not force:
            raise CommandError(
                "Refusing to seed demo data while DEBUG is off (production?). "
                "Pass --force if you really mean it."
            )
        tournament = Tournament.objects.filter(slug=slug).first()
        if tournament is None and not self.default_slug:
            raise CommandError(f"No tournament with slug {slug!r}.")
        if tournament and tournament.is_archived:
            raise CommandError(
                f"Tournament {slug!r} is archived and read-only; unarchive it first."
            )
        self.slug, self.options = slug, options
        self.seed(tournament)

    def leagues(self, tournament):
        return tournament.leagues.filter(league_type__in=self.sports).order_by("order", "pk")

    def seed(self, tournament):
        raise NotImplementedError
