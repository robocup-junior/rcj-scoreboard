"""Fill a tournament with demo inspection data for manual testing and screenshots.

For each soccer and rescue league: the RCJ checklist copied from the site library, a "Check-in"
point (rescue also "Before each run" when the league has runs), robots per team and recorded
inspections (about half passed, a few failed, one conditional) plus photos (one per photo slot of
the checklist for the first inspected teams, and a team photo when it asks for one). The rest stays
uninspected so "Due today" has rows. Rows are looked up before they are made, so a second run
adds nothing.
"""

import io
from decimal import Decimal

from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from PIL import Image, ImageDraw

from core.audit import audit_context
from core.league_catalog import catalog_entry_for
from core.models import League, Tournament
from inspection import checklists, points
from inspection.forms import PhotoForm
from inspection.library import import_bundled
from inspection.models import (
    ChecklistTemplate,
    Inspection,
    InspectionPoint,
    InspectionResult,
    LeagueInspection,
    Photo,
)
from inspection.photo_slots import league_plan
from inspection.service import mint_robots, sync_conditions, tournament_today

DEMO_MARKER = {"seed_inspection_demo": True}
SPORTS = (League.Type.SOCCER, League.Type.RESCUE)
PHOTO_CAPTION = "Demo photo"
CONDITION = "Cover the exposed battery connector"
COLOURS = ("#2b6cb0", "#2f855a", "#b7791f", "#9b2c2c")


class Command(BaseCommand):
    help = "Add demo robot inspections to the soccer and rescue leagues of a tournament."

    def add_arguments(self, parser):
        parser.add_argument("--slug", required=True, help="Tournament slug.")
        parser.add_argument("--force", action="store_true", help="Allow running with DEBUG off.")

    def handle(self, *args, slug, force, **options):
        if not settings.DEBUG and not force:
            raise CommandError(
                "Refusing to seed demo data while DEBUG is off (production?). "
                "Pass --force if you really mean it."
            )
        tournament = Tournament.objects.filter(slug=slug).first()
        if tournament is None:
            raise CommandError(f"No tournament with slug {slug!r}.")
        if tournament.is_archived:
            raise CommandError(f"Tournament {slug!r} is archived and read-only.")
        if not ChecklistTemplate.objects.filter(tournament__isnull=True).exists():
            import_bundled()
        self.today = tournament_today(tournament)
        self.stats = {"passed": 0, "failed": 0, "conditional": 0, "photos": 0}
        with transaction.atomic(), audit_context(additional_data=DEMO_MARKER):
            for league in tournament.leagues.filter(league_type__in=SPORTS).order_by("order", "pk"):
                self._league(league)
        self.stdout.write(
            f"Inspection demo for {slug}: {self.stats['passed']} passed, "
            f"{self.stats['failed']} failed, {self.stats['conditional']} conditional, "
            f"{self.stats['photos']} photos added."
        )

    # -- one league ------------------------------------------------------------------

    def _league(self, league):
        checklist = self._checklist(league)
        if checklist is None:
            self.stdout.write(f"  {league.abbrev}: no checklist, skipped")
            return
        self._points(league, checklist)
        setup = LeagueInspection.objects.get(league=league)
        teams = list(league.teams.order_by("pk"))
        mint_robots(teams, setup)
        # The plan is by position in the league, so a second run finds every team done.
        for team, result in zip(teams, self._plan(len(teams)), strict=True):
            if result and not Inspection.objects.filter(robot__team=team).exists():
                self._inspect(team, league, result)
        self._photos(league, teams)
        self.stdout.write(f"  {league.abbrev}: {len(teams)} teams, {checklist.name}")

    def _checklist(self, league):
        existing = ChecklistTemplate.objects.filter(
            tournament=league.tournament, name=f"{league.name} checklist", archived=False
        ).first()
        if existing is not None:
            return existing
        entry = catalog_entry_for(league)
        category = (entry.inspection_category if entry else "") or (
            LeagueInspection.category_choices_for_league_type(league.league_type) or [("", "")]
        )[0][0]
        if not category:
            return None
        return checklists.seed_league_checklist(league, category)

    def _points(self, league, checklist):
        wanted = [("Check-in", InspectionPoint.Moment.ONCE)]
        if league.league_type == League.Type.RESCUE and self._has_runs(league):
            wanted.append(("Before each run", InspectionPoint.Moment.BEFORE_EACH))
        for name, moment in wanted:
            if not InspectionPoint.objects.filter(league=league, name=name, active=True).exists():
                points.add_point(league, name=name, moment=moment, checklist_id=checklist.pk)

    @staticmethod
    def _has_runs(league) -> bool:
        from rescue.models import RescueRun

        return RescueRun.objects.filter(stage__league=league).exists()

    @staticmethod
    def _plan(count):
        """Per team in order: half pass, then a few fail, one conditional, the rest nothing."""
        passed = (count + 1) // 2
        failed = min(3, max(1, count // 6)) if count > passed + 1 else 0
        conditional = 1 if count > passed + failed else 0
        rest = count - passed - failed - conditional
        return ["pass"] * passed + ["fail"] * failed + ["conditional"] * conditional + [None] * rest

    # -- records ---------------------------------------------------------------------

    def _inspect(self, team, league, result):
        point = checklists.point_for_recording(league)
        version = point.checklist.current_version()
        criteria = version.criteria()
        for robot in team.robots.all():
            inspection = Inspection.objects.create(
                robot=robot,
                inspection_date=self.today,
                result=result,
                point=point,
                checklist_version=version,
                notes="Demo data." if result != "pass" else "",
            )
            for index, crit in enumerate(criteria):
                ok = not (result != "pass" and index == 0)
                InspectionResult.objects.create(
                    inspection=inspection,
                    criterion_key=crit.key,
                    passed=ok,
                    **self._values(crit, ok),
                )
            if result == "conditional":
                sync_conditions(inspection, [CONDITION])
        self.stats[{"pass": "passed", "fail": "failed"}.get(result, result)] += 1

    @staticmethod
    def _values(crit, ok):
        if crit.kind == "choice":
            return crit.values(next(iter(sorted(crit.passing)), ""))
        if crit.kind in ("number", "battery"):
            limit = crit.limit or 100.0
            return crit.values(Decimal(str(round(limit * (0.9 if ok else 1.2), 2))))
        return crit.values(crit.expected if ok else not crit.expected)

    # -- photos ----------------------------------------------------------------------

    def _photos(self, league, teams):
        """A photo of every slot of the checklist for the robots of the first two inspected teams
        and, when the checklist asks for one, a team photo, once per league."""
        if Photo.objects.filter(tournament=league.tournament, team__league=league).exists():
            return
        if Photo.objects.filter(
            tournament=league.tournament, robot__team__league=league, caption=PHOTO_CAPTION
        ).exists():
            return
        plan = league_plan(league)
        inspected = [t for t in teams if Inspection.objects.filter(robot__team=t).exists()]
        for team in inspected[:2]:
            for robot in team.robots.order_by("number"):
                for slot in plan.slots:
                    label = f"{team.name} robot {robot.number} {slot['label'].lower()}"
                    self._photo(team, robot, label, slot["key"])
        if inspected and plan.team_photo:
            self._photo(inspected[-1], None, f"{inspected[-1].name} team", Photo.SLOT_OTHER)

    def _photo(self, team, robot, label, slot):
        image = Image.new("RGB", (640, 480), COLOURS[(team.pk + (robot.pk if robot else 0)) % 4])
        ImageDraw.Draw(image).text((24, 24), label, fill="white")
        buffer = io.BytesIO()
        image.save(buffer, format="PNG")
        upload = SimpleUploadedFile(
            f"demo-{team.pk}.png", buffer.getvalue(), content_type="image/png"
        )
        form = PhotoForm({"caption": PHOTO_CAPTION, "slot": slot}, {"image": upload})
        if not form.is_valid():
            raise CommandError(f"Demo photo rejected: {form.errors.as_text()}")
        photo = form.save(commit=False)
        photo.photo_date = self.today
        if robot is not None:
            photo.robot = robot
            photo.inspection = robot.inspections.filter(inspection_date=self.today).first()
        else:
            photo.team = team
        photo.thumbnail.save(form.thumbnail.name, form.thumbnail, save=False)
        photo.save()
        self.stats["photos"] += 1
