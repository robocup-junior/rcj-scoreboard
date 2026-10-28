"""Tournament fixes that have no page yet. Break-glass: see core/break_glass.py.

Changes to the tournament itself show in its Activity, marked ``via: "cli"``. Host changes
are written the same way, so they show there as soon as hosts are audited.
"""

from django.core.management.base import CommandError

from core.break_glass import BreakGlassCommand
from core.models import Tournament, TournamentMembership


def _host_label(membership):
    return f"host {membership.user.email} of {membership.tournament.slug}"


class Command(BreakGlassCommand):
    help = "Add or remove hosts, unarchive, or move a tournament to another region."

    def add_actions(self):
        hosts = self.add_sub_actions("host", "Add or remove a host of tournament SLUG.")
        add = self.add_action(
            "add",
            "Make EMAIL a host of SLUG; creates a passwordless account if needed.",
            under=hosts,
        )
        add.add_argument("slug")
        add.add_argument("email")
        remove = self.add_action("remove", "Remove EMAIL as a host of SLUG.", under=hosts)
        remove.add_argument("slug")
        remove.add_argument("email")
        unarchive = self.add_action("unarchive", "Make archived tournament SLUG editable again.")
        unarchive.add_argument("slug")
        set_region = self.add_action(
            "set-region", "Move tournament SLUG to REGION (its region admins change with it)."
        )
        set_region.add_argument("slug")
        set_region.add_argument("region", help="A region slug from core/regions.py.")

    def _tournament(self, slug):
        tournament = Tournament.objects.filter(slug=slug).first()
        if tournament is None:
            raise CommandError(f"No tournament with the slug {slug!r}.")
        return tournament

    def do_host_add(self, slug, email):
        tournament = self._tournament(slug)
        user = self.find_or_build_user(email)
        self.require_active(user)
        self.save_new_user(user)
        if (
            user.pk is not None
            and TournamentMembership.objects.filter(user=user, tournament=tournament).exists()
        ):
            self.unchanged(f"{user.email} is already a host of {tournament.slug}")
            return
        membership = TournamentMembership(
            user=user, tournament=tournament, role=TournamentMembership.Role.HOST
        )
        self.create(membership, _host_label(membership))

    def do_host_remove(self, slug, email):
        tournament = self._tournament(slug)
        user = self.find_user(email)
        membership = (
            TournamentMembership.objects.filter(user=user, tournament=tournament)
            .select_related("user", "tournament")
            .first()
        )
        if membership is None:
            self.unchanged(f"{user.email} is not a host of {tournament.slug}")
            return
        self.delete(membership, _host_label(membership))

    def do_unarchive(self, slug):
        tournament = self._tournament(slug)
        if not self.set_fields(
            tournament, f"tournament {tournament.slug}", is_archived=False, archived_at=None
        ):
            self.unchanged(f"{tournament.slug} is not archived")

    def do_set_region(self, slug, region):
        tournament = self._tournament(slug)
        region = self.check_region(region)
        if not self.set_fields(tournament, f"tournament {tournament.slug}", region=region):
            self.unchanged(f"{tournament.slug} is already in {region}")
