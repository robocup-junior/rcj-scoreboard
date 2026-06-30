"""Import published matches from a CatiGoal tournament into this app.

Usage:
  manage.py import_catigoal <SLUG> --region <region-slug> [--dry-run]
      [--default-country XX] [--timezone IANA] [--actor-email a@b.c]
      [--base-url https://catigoal.com] [--replace-imported]
"""

import zoneinfo

from django.core.management.base import BaseCommand, CommandError

from core.models import Region
from soccer.catigoal.client import DEFAULT_BASE_URL, CatigoalError, fetch_feed
from soccer.catigoal.committer import ImportConflict, commit_plan
from soccer.catigoal.dto import parse_feed
from soccer.catigoal.params import ImportParams
from soccer.catigoal.planner import build_plan
from soccer.catigoal.snapshot import load_snapshot


class Command(BaseCommand):
    help = "Import published matches from a CatiGoal tournament."

    def add_arguments(self, parser):
        parser.add_argument("slug")
        parser.add_argument("--region", required=True)
        parser.add_argument("--dry-run", action="store_true")
        parser.add_argument("--default-country", default="")
        parser.add_argument("--timezone", default=None)
        parser.add_argument("--actor-email", default=None)
        parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
        parser.add_argument("--replace-imported", action="store_true")
        parser.add_argument(
            "--import-scores",
            action="store_true",
            help="Import CatiGoal goals as completed results (points recomputed "
            "from the scheme), instead of empty scheduled fixtures.",
        )

    def handle(self, *args, **opts):
        slug = opts["slug"]
        if not Region.objects.filter(slug=opts["region"]).exists():
            raise CommandError(f"Region {opts['region']!r} does not exist.")

        # The web form constrains the timezone to a choices list; the CLI does
        # not, so validate an override up front — otherwise a typo would raise
        # an uncaught ZoneInfoNotFoundError deep in commit_plan's date parsing.
        if opts["timezone"]:
            try:
                zoneinfo.ZoneInfo(opts["timezone"])
            except (zoneinfo.ZoneInfoNotFoundError, ValueError) as exc:
                raise CommandError(
                    f"--timezone {opts['timezone']!r} is not a valid IANA timezone."
                ) from exc

        try:
            feed = parse_feed(fetch_feed(slug, base_url=opts["base_url"]))
        except CatigoalError as exc:
            raise CommandError(f"Could not fetch the CatiGoal feed for {slug!r}: {exc}") from exc
        params = ImportParams(
            region_slug=opts["region"],
            slug=slug.upper(),
            timezone=opts["timezone"],
            default_country=opts["default_country"],
            replace_imported=opts["replace_imported"],
            import_scores=opts["import_scores"],
        )
        snap = load_snapshot(slug)
        plan = build_plan(feed, params, snap)

        flagged = [w for w in plan.warnings if w.kind == "country_unresolved"]
        if flagged and not params.default_country:
            self.stderr.write("\n".join(w.message for w in flagged))
            raise CommandError(
                f"{len(flagged)} team(s) have no resolvable country; pass --default-country XX."
            )

        if any(w.kind == "timezone_missing" for w in plan.warnings) and not params.timezone:
            raise CommandError(
                f"CatiGoal published no timezone for {slug!r}; pass --timezone "
                f"(e.g. --timezone Europe/Rome)."
            )

        self._print_summary(plan)
        if opts["dry_run"]:
            self.stdout.write(self.style.WARNING("DRY RUN — nothing written."))
            return

        if snap.has_non_catigoal_matches and not params.replace_imported:
            raise CommandError(
                "Tournament has local non-CatiGoal matches; pass --replace-imported to merge."
            )

        actor = self._resolve_actor(opts["actor_email"])
        try:
            result = commit_plan(plan, params, actor=actor)
        except ImportConflict as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            self.style.SUCCESS(
                f"Imported: created={result.created} updated={result.updated} "
                f"skipped={result.skipped}"
            )
        )

    def _print_summary(self, plan):
        s = plan.summary()
        self.stdout.write(f"Tournament: {plan.tournament.name} ({plan.tournament.action.value})")
        for k in ("leagues", "stages", "teams", "venues", "matches", "referees"):
            self.stdout.write(f"  {k:10}: {s[k]}")
        self.stdout.write(f"  stage_entries: {s['stage_entries']}")
        if plan.warnings:
            self.stdout.write(self.style.WARNING(f"  {len(plan.warnings)} warning(s):"))
            for w in plan.warnings[:50]:
                self.stdout.write(f"    [{w.kind}] {w.message}")

    def _resolve_actor(self, email):
        from django.contrib.auth import get_user_model

        User = get_user_model()
        if email:
            try:
                return User.objects.get(email__iexact=email)
            except User.DoesNotExist:
                raise CommandError(f"No user with email {email!r}.") from None
        actor = User.objects.filter(is_superuser=True).order_by("pk").first()
        if actor is None:
            raise CommandError("No --actor-email given and no superuser exists.")
        return actor
