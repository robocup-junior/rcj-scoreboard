"""Replay a CatiGoal event through the scoreboard and report the differences (#385).

    manage.py catigoal_replay_export GO2026 /private/go2026.json      # GETs only
    manage.py replay_catigoal /private/go2026.json --report-md /private/report.md

Creates a NEW tournament (``--slug``, default ``replay-<catigoal code>``) and never touches
one it did not create: an existing slug is refused unless it carries the replay marker and
``--reset`` is given. Refuses to run with DEBUG off unless ``--force``.
"""

import json
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from core.models import Tournament, User
from soccer.catigoal.replay import REPLAY_MARKER, Replay, ReplayError

REPLAY_HOST_EMAIL = "replay-host@example.org"


def delete_replay_tournament(tournament):
    """Bottom-up delete (referee and team links are PROTECT), as ``seed_demo --reset``."""
    from core.models import StageEntry
    from soccer.models import Match, MatchReferee

    MatchReferee.objects.filter(match__stage__league__tournament=tournament).delete()
    Match.objects.filter(stage__league__tournament=tournament).delete()
    StageEntry.objects.filter(stage__league__tournament=tournament).delete()
    tournament.delete()


class Command(BaseCommand):
    help = "Replay a CatiGoal export (catigoal_replay_export) and compare every step."

    def add_arguments(self, parser):
        parser.add_argument("export", help="JSON written by catigoal_replay_export")
        parser.add_argument("--slug", help="Tournament slug (default: replay-<code>)")
        parser.add_argument("--region", default="global")
        parser.add_argument("--report-json", help="Write the full report as JSON here.")
        parser.add_argument("--report-md", help="Write the difference table as Markdown here.")
        parser.add_argument(
            "--reset", action="store_true", help="Delete an earlier replay with this slug first."
        )
        parser.add_argument("--force", action="store_true", help="Allow running with DEBUG off.")

    def handle(self, *args, export, slug, region, report_json, report_md, reset, force, **opts):
        if not settings.DEBUG and not force:
            raise CommandError(
                "Refusing to replay while DEBUG is off (production?). Pass --force if you mean it."
            )
        data = json.loads(Path(export).read_text(encoding="utf-8"))
        code = (data.get("source") or {}).get("slug") or "event"
        slug = slug or f"replay-{code.lower()}"
        existing = Tournament.objects.filter(slug=slug).first()
        if existing is not None:
            if existing.external_ref.get(REPLAY_MARKER) is not True:
                raise CommandError(
                    f"Tournament {slug!r} exists and was not created by replay_catigoal; "
                    "leaving it alone."
                )
            if not reset:
                raise CommandError(f"Tournament {slug!r} exists; pass --reset to replace it.")
            if existing.is_archived:
                raise CommandError(f"Tournament {slug!r} is archived; unarchive it first.")
            with transaction.atomic():
                delete_replay_tournament(existing)
            self.stdout.write(f"Deleted the earlier replay {slug!r}.")

        actor, _ = User.objects.get_or_create(email=REPLAY_HOST_EMAIL)
        try:
            with transaction.atomic():
                report = Replay(data, slug=slug, actor=actor, region=region).run()
        except ReplayError as exc:
            raise CommandError(str(exc)) from exc

        for step in report.steps:
            self.stdout.write(f"  {step}")
        self.stdout.write("")
        self.stdout.write(report.summary_table())
        self.stdout.write("")
        self.stdout.write(report.markdown_table())
        for abbrev, why in report.stopped.items():
            self.stdout.write(f"Stopped {abbrev}: {why}")
        if report_json:
            Path(report_json).write_text(
                json.dumps(report.as_dict(), ensure_ascii=False, indent=1), encoding="utf-8"
            )
        if report_md:
            Path(report_md).write_text(
                f"{report.summary_table()}\n\n{report.markdown_table()}\n", encoding="utf-8"
            )
        self.stdout.write(f"Replayed into tournament {slug!r}.")
