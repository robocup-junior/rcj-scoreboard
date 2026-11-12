"""Rename leagues that still carry a retired name ("Soccer Entry Lightweight", ...) (#379).

League names are host data and past tournaments rightly keep the names of their year, so
nothing renames on its own: old names are simply recognised (``core.league_catalog``). This
command renames them when a host asks. It is a dry run unless ``--apply`` is given.

For each league of a non-archived tournament whose name is a retired alias, it
* renames the league to the catalog name, if that name is free in the tournament;
* sets ``catalog_key`` (if no other league of the tournament has it);
* switches an ``infrared`` inspection profile to ``entry_ir`` for an Entry Infrared league
  that has no recorded inspection (a recorded one is keyed to the old checklist);
* never changes ``abbrev``: the code is part of URLs and match codes.
Every change is an audited save.
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from core.archive import TournamentArchived, lock_tournament
from core.audit import audit_context
from core.league_catalog import catalog_entry_for, is_retired_name
from core.models import League
from soccer.inspection_checklists import seed_checklist
from soccer.models import Inspection, InspectionChecklist, LeagueInspectionProfile


def plan_for(league):
    """What would change for ``league``: ``(changes, skipped_reason)``; one of them is empty."""
    entry = catalog_entry_for(league)
    if entry is None or not is_retired_name(league.name):
        return [], ""
    siblings = League.objects.filter(tournament_id=league.tournament_id).exclude(pk=league.pk)
    if siblings.filter(name__iexact=entry.name).exists():
        return [], f"the name {entry.name!r} is already taken in this tournament"
    changes = [("name", league.name, entry.name)]
    if not league.catalog_key and not siblings.filter(catalog_key=entry.key).exists():
        changes.append(("catalog_key", "", entry.key))
    profile = getattr(league, "inspection_profile", None)
    if (
        profile is not None
        and entry.inspection_category == LeagueInspectionProfile.Category.ENTRY_INFRARED
        and profile.category == LeagueInspectionProfile.Category.INFRARED
        and not Inspection.objects.filter(robot__team__league=league).exists()
    ):
        changes.append(("inspection checklist", profile.category, entry.inspection_category))
    return changes, ""


class Command(BaseCommand):
    help = "Rename leagues with a retired name (Lightweight, Open) to their catalog name."

    def add_arguments(self, parser):
        parser.add_argument(
            "--apply", action="store_true", help="Make the changes. Without it: a dry run."
        )

    def handle(self, *args, apply=False, **options):
        leagues = (
            League.objects.filter(league_type=League.Type.SOCCER, tournament__is_archived=False)
            .select_related("tournament")
            .order_by("tournament_id", "order")
        )
        renamed = skipped = 0
        for league in leagues:
            changes, reason = plan_for(league)
            where = f"{league.tournament.slug}/{league.abbrev}"
            if reason:
                skipped += 1
                self.stdout.write(f"skip   {where} {league.name!r}: {reason}")
                continue
            if not changes:
                continue
            summary = "; ".join(f"{field}: {old!r} -> {new!r}" for field, old, new in changes)
            if not apply:
                self.stdout.write(f"would  {where}: {summary}")
                renamed += 1
                continue
            if self._apply(league):
                renamed += 1
                self.stdout.write(f"done   {where}: {summary}")
            else:
                skipped += 1
                self.stdout.write(f"skip   {where}: the tournament was archived or changed")
        verb = "Renamed" if apply else "Would rename"
        self.stdout.write(self.style.SUCCESS(f"{verb} {renamed} league(s); skipped {skipped}."))
        if not apply and renamed:
            self.stdout.write("Dry run. Run again with --apply to make these changes.")

    def _apply(self, league) -> bool:
        try:
            with audit_context(additional_data={"source": "cli"}), transaction.atomic():
                lock_tournament(league.tournament_id)
                league = League.objects.select_for_update().get(pk=league.pk)
                changes, reason = plan_for(league)  # re-read under the lock
                if reason or not changes:
                    return False
                entry = catalog_entry_for(league)
                league.name = entry.name
                fields = ["name"]
                if any(field == "catalog_key" for field, _old, _new in changes):
                    league.catalog_key = entry.key
                    fields.append("catalog_key")
                league.save(update_fields=fields)
                if any(field == "inspection checklist" for field, _old, _new in changes):
                    # Nothing was recorded, so the points can use the new league's checklist.
                    checklist_name = f"{entry.name} checklist"
                    checklist = InspectionChecklist.objects.filter(
                        tournament_id=league.tournament_id, name=checklist_name, archived=False
                    ).first() or seed_checklist(
                        league.tournament, entry.inspection_category, checklist_name
                    )
                    for point in league.inspection_points.filter(active=True):
                        point.checklist = checklist
                        point.save(update_fields=["checklist"])
        except TournamentArchived:
            return False
        return True
