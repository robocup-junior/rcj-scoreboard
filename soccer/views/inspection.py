"""Robot inspection: league profile, dashboard, per-robot recording, photos and modules."""

import datetime
import re
from functools import cached_property
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.archive_views import TournamentLockedPostMixin
from core.crud import FormPageMixin
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin
from core.models import League, Team, tournament_tz
from core.nav import safe_next_url
from core.roles import Cap, Sport
from inspection.checklists import checklist_for as checklist_for_league
from inspection.checklists import point_for_recording, rulebook_criteria
from inspection.criteria import BATTERY, CHOICE, describe_battery
from inspection.forms import PhotoForm, build_inspection_form_class
from inspection.hub import tab_bar
from inspection.models import (
    ChecklistTemplate,
    Inspection,
    InspectionResult,
    Photo,
    Robot,
)
from inspection.photos import ROBOT_PHOTO_MAX_BYTES
from inspection.service import (
    clear_if_all_met,
    clear_open_conditional,
    day_bounds,
    league_inspection_robots,
    mint_robots,
    robots_per_team,
    rollup_status,
    sync_conditions,
    tournament_today,
)
from soccer.inspection_gate import (
    first_match_starts,
    match_key,
    match_occasion,
    matches_by_occasion,
)
from soccer.match_numbers import find_match
from soccer.models import Module
from soccer.module_forms import ModuleForm
from soccer.modules import MAC_PATTERN, normalize_mac


def _requested_date(request, today):
    try:
        return datetime.date.fromisoformat(request.GET.get("date") or "")
    except ValueError:
        return today


def _form_error_text(form):
    return "; ".join(e for errors in form.errors.values() for e in errors)


class _NextMatches:
    """The dashboard's every-game "Next match" column."""

    def _next_matches(self, teams, view_date, tz) -> dict:
        """``{team_id: {"match", "clearance"}}``: each team's first unreported game that day."""

        from soccer.inspection_gate import match_clearances
        from soccer.models import Match

        start, end = day_bounds(view_date, tz)
        ids = [team.pk for team in teams]
        matches = list(
            Match.objects.filter(
                scheduled_start__gte=start,
                scheduled_start__lt=end,
                status=Match.Status.SCHEDULED,
                is_bye=False,
            )
            .filter(Q(home_team_id__in=ids) | Q(away_team_id__in=ids))
            .select_related("home_team", "away_team", "stage__league__tournament")
            .order_by("scheduled_start", "pk")
        )
        clearances = match_clearances(matches)
        found = {}
        for match in matches:
            for side in ("home", "away"):
                team_id = getattr(match, f"{side}_team_id")
                if team_id in ids and team_id not in found and (match.pk, side) in clearances:
                    found[team_id] = {"match": match, "clearance": clearances[(match.pk, side)]}
        return found


class LeagueInspectionDashboardView(
    _NextMatches, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView
):
    template_name = "soccer/inspection/dashboard.html"
    required_caps = Cap.SOCCER_INSPECT

    def get_context_data(self, **kwargs):
        tz = tournament_tz(self.tournament)
        today = tournament_today(self.tournament)
        view_date = _requested_date(self.request, today)
        is_today = view_date == today
        teams = list(self.league.teams.order_by("name"))
        starts = first_match_starts((team.pk for team in teams), view_date, tz)
        profile = getattr(self.league, "inspection_setup", None)
        archived = self.tournament.is_archived
        if profile is not None and not archived:  # an archived tournament is read-only
            mint_robots(teams, profile)
        robots = league_inspection_robots(teams, profile, view_date)
        if archived:  # the robot page 404s for a number without a row, so don't link to it
            existing = _existing_robot_numbers(teams)
            robots = {
                pk: [row for row in rows if (pk, row["robot"]) in existing]
                for pk, rows in robots.items()
            }
        names = {
            (team_id, number): name
            for team_id, number, name in Robot.objects.filter(team__in=teams)
            .exclude(name="")
            .values_list("team_id", "number", "name")
        }
        for team_id, team_robots in robots.items():
            for row in team_robots:
                row["name"] = names.get((team_id, row["robot"]), "")
        every_game = profile is not None and profile.mode == profile.Mode.EVERY_GAME
        next_matches = self._next_matches(teams, view_date, tz) if every_game else {}
        only_cant_play = every_game and self.request.GET.get("cant_play") == "1"
        now = timezone.now()
        rows = []
        for team in teams:
            first_match = starts.get(team.pk)
            row = {
                "team": team,
                "robots": robots[team.pk],
                "status": rollup_status(robots[team.pk]),
                "first_match": first_match,
                "started": is_today and first_match is not None and first_match <= now,
                "next_match": next_matches.get(team.pk),
            }
            if only_cant_play and not (
                row["next_match"] and row["next_match"]["clearance"].blocked
            ):
                continue
            rows.append(row)
        # Soonest first so teams about to play stand out; teams without a match that day last.
        rows.sort(key=lambda row: (row["first_match"] is None, row["first_match"] or now))
        return super().get_context_data(
            view_date=view_date,
            is_today=is_today,
            is_past=view_date < today,
            is_future=view_date > today,
            rows=rows,
            display_tz=tz,
            has_profile=profile is not None,
            mode_label=profile.get_mode_display() if profile is not None else "",
            every_game=every_game,
            only_cant_play=only_cant_play,
            cant_play_count=sum(1 for n in next_matches.values() if n["clearance"].blocked),
            **kwargs,
        )


class InspectionSurplusRobotsView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView
):
    """Robots above the profile's ``robots_per_team``: list them and delete the ticked ones."""

    template_name = "soccer/inspection/surplus_robots.html"
    required_caps = Cap.LEAGUE_CONFIGURE

    def surplus(self):
        profile = getattr(self.league, "inspection_setup", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return Robot.objects.filter(
            team__league=self.league, number__gt=robots_per_team(profile)
        ).select_related("team")

    def get_context_data(self, **kwargs):
        robots = list(
            self.surplus()
            .annotate(
                inspection_count=Count("inspections", distinct=True),
                photo_count=Count("photos", distinct=True),
            )
            .order_by("team__name", "number")
        )
        return super().get_context_data(
            robots=robots, profile=self.league.inspection_setup, **kwargs
        )

    def locked_post(self, request, *args, **kwargs):
        ids = [pk for pk in request.POST.getlist("robot") if re.fullmatch("[0-9]+", pk)]
        deleted = 0
        for robot in self.surplus().filter(pk__in=ids):
            robot.delete()  # per row: the cascade is logged
            deleted += 1
        if deleted:
            noun = "robot" if deleted == 1 else "robots"
            messages.success(request, f"Deleted {deleted} surplus {noun}.")
        else:
            messages.info(request, "No robots were ticked.")
        return redirect(self.url("soccer:inspection_surplus_robots"))


def scanned_robot(tournament, raw, league=None):
    """The robot a scanned module MAC belongs to, or the user-facing error string. With a
    ``league`` the robot must be of it; without, any league of the tournament will do."""
    mac = normalize_mac(raw)
    if not re.fullmatch(MAC_PATTERN, mac):
        return "Scanned QR code is not a valid module MAC address."
    if league is not None and getattr(league, "inspection_setup", None) is None:
        return "League is not inspectable."
    module = (
        Module.objects.select_related("robot__team__league__inspection_setup")
        .filter(tournament=tournament, mac_address__iexact=mac)
        .first()
    )
    if module is None:
        return f"No registered module with MAC {mac}."
    robot = module.robot
    if robot is None:
        return f"Module {mac} is registered but not assigned to a robot."
    if league is not None and robot.team.league_id != league.id:
        return (
            f"Module {mac} belongs to {robot.team.league.abbrev}/{robot.team.name}, "
            "not this league."
        )
    profile = getattr(robot.team.league, "inspection_setup", None)
    if profile is None:
        return f"Module {mac} belongs to a league without inspection."
    if robot.number > robots_per_team(profile):
        return f"Module {mac} belongs to a robot outside this league's inspection profile."
    return robot


class InspectionScanRobotView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """Resolve a scanned module MAC to the league's robot page, or bounce to the dashboard."""

    required_caps = Cap.SOCCER_INSPECT

    def get(self, request, *args, **kwargs):
        found = scanned_robot(self.tournament, request.GET.get("mac_address", ""), self.league)
        if isinstance(found, str):
            messages.error(request, found)
            return redirect(self.url("soccer:inspection_dashboard"))
        return redirect(
            self.url("soccer:robot_inspection", team_pk=found.team.pk, number=found.number)
        )


def _existing_robot_numbers(teams) -> set:
    """``{(team_id, number)}`` of the Robot rows that exist for ``teams``."""
    return set(Robot.objects.filter(team__in=teams).values_list("team_id", "number"))


class _RobotScopedMixin(CapabilityRequiredMixin, LeagueScopedMixin):
    """Resolve the URL's robot within this league's profile; anything foreign 404s."""

    required_caps = Cap.SOCCER_INSPECT

    @cached_property
    def profile(self):
        profile = getattr(self.league, "inspection_setup", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return profile

    @cached_property
    def robot(self):
        # Mint only numbers the profile fields: a stray row would count as uninspected forever.
        number = self.kwargs["number"]
        if not 1 <= number <= robots_per_team(self.profile):
            raise Http404("No such robot in this league's inspection profile.")
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        if self.tournament.is_archived:  # read-only: a GET must not insert rows either
            return get_object_or_404(Robot, team=team, number=number)
        robot, _ = Robot.objects.get_or_create(team=team, number=number)
        return robot

    def redirect_to_robot(self, saved=None, anchor=None, match=None):
        """Back to the robot page; ``saved`` flashes that section, ``anchor`` scrolls to it."""
        kwargs = {"team_pk": self.kwargs["team_pk"], "number": self.kwargs["number"]}
        url = self.url("soccer:robot_inspection", **kwargs)
        query = {key: value for key, value in (("saved", saved), ("match", match)) if value}
        if query:
            url += "?" + urlencode(query)
        if anchor:
            url += f"#{anchor}"
        return redirect(url)

    def posted_day(self, today):
        """The day a POST is about: always today. An inspection of another day is never changed."""
        try:
            day = datetime.date.fromisoformat(self.request.POST.get("date") or "")
        except ValueError:
            day = today
        if day != today:
            raise PermissionDenied("An inspection of an earlier day cannot be changed.")
        return day

    def requested_match(self, code):
        """The match a pre-game inspection is for: ``(match, error)``; ``(None, None)`` without one."""
        from soccer.inspection_gate import pregame_match_error

        if not code:
            return None, None
        match = find_match(self.tournament, code)
        if match is None or match.number is None:
            return None, f"No match {code} in this tournament."
        error = pregame_match_error(self.robot, self.profile, match)
        return (None, error) if error else (match, None)

    def day_inspection(self, day, match=None):
        """The robot's record for ``day`` (the plain one), or the one for ``match``."""
        records = self.robot.inspections.all()
        if match is not None:
            return records.filter(occasion=match_occasion(match)).first()
        return records.filter(inspection_date=day, occasion="").first()

    def day_entries(self, day, match=None):
        """Every inspection of the robot on ``day``, labelled: the plain one, then per match.

        ``match``: its record is listed too, whatever day it was recorded on.
        """
        on_day = Q(inspection_date=day)
        if match is not None:
            on_day |= Q(occasion=match_occasion(match))
        records = list(
            self.robot.inspections.filter(on_day)
            .select_related("checklist_version__checklist", "cleared_by")
            .order_by("pk")
        )
        matches = matches_by_occasion(r.occasion for r in records if r.occasion)
        every_game = self.profile.mode == self.profile.Mode.EVERY_GAME
        entries = []
        for record in records:
            match = matches.get(record.occasion)
            if match is not None:
                label = f"Before match {match.code}"
                teams = " vs ".join(t.name for t in (match.home_team, match.away_team) if t)
                label += f" ({teams})" if teams else ""
            else:
                label = "Extra inspection" if every_game else "Daily inspection"
            entries.append({"inspection": record, "label": label, "match": match})
        # The plain record first, then the matches in the order they are played.
        entries.sort(
            key=lambda e: (
                e["match"] is not None,
                e["match"].scheduled_start is None if e["match"] else False,
                e["match"].scheduled_start if e["match"] and e["match"].scheduled_start else 0,
            )
        )
        return entries

    def open_conditional(self):
        """The robot's clearance when its latest inspection is an open Conditional (any day)."""
        from inspection.rules import Need, day_clearances

        clearance = day_clearances(
            [self.robot.team], self.profile, tournament_today(self.tournament)
        )[self.robot.team_id]
        robot = clearance.robots[self.robot.number - 1]
        return robot if Need.CONDITIONS in robot.needs else None

    def robot_context(self, **kwargs):
        numbers = range(1, robots_per_team(self.profile) + 1)
        if self.tournament.is_archived:  # only rows that exist; the rest would 404
            existing = _existing_robot_numbers([self.robot.team])
            numbers = [n for n in numbers if (self.robot.team_id, n) in existing]
        others = [n for n in numbers if n != self.robot.number]
        return self.get_context_data(
            robot=self.robot,
            team=self.robot.team,
            other_robots=others,
            open_block=self.open_conditional(),
            open_warns=self.profile.on_missing == "warn",
            can_clear_conditions=self.holds(Cap.SOCCER_INSPECTION_OVERRIDE),
            **kwargs,
        )


def photo_context(robot, day):
    """The photos taken on ``day``: one per Top/Front/Bottom slot, plus numbered Others."""
    photos = list(robot.photos.filter(photo_date=day).order_by("created_at", "pk"))
    slots = {slot: None for slot in Photo.STANDARD_SLOTS}
    others = []
    for photo in photos:
        if photo.slot in slots:
            slots[photo.slot] = photo
        else:
            others.append(photo)
    labels = dict(Photo.SLOT_CHOICES)
    return {
        "photo_slots": [(slot, labels[slot], photo) for slot, photo in slots.items()],
        "other_photos": others,
        "photo_max_bytes": ROBOT_PHOTO_MAX_BYTES,
        "photo_max_mb": ROBOT_PHOTO_MAX_BYTES // (1024 * 1024),
    }


class RobotInspectionView(TournamentLockedPostMixin, _RobotScopedMixin, TemplateView):
    """Record today's inspection for one robot; a recorded inspection and ``?date=`` are read-only."""

    template_name = "soccer/inspection/robot.html"

    def get(self, request, *args, **kwargs):
        today = tournament_today(self.tournament)
        view_date = _requested_date(request, today)
        compare = request.GET.get("compare") or ""
        if compare or view_date != today:
            # A match record compared: "New inspection" stays on that match.
            compared = (
                self.robot.inspections.filter(pk=int(compare)).first()
                if re.fullmatch("[0-9]{1,18}", compare)
                else None
            )
            match = (
                matches_by_occasion([compared.occasion]).get(compared.occasion)
                if compared
                else None
            )
            return self._render_readonly(view_date, today, match=match)
        match, error = self.requested_match(request.GET.get("match"))
        recorded = self._recorded_match(request.GET.get("match")) if error else None
        if recorded is not None:
            # A match that can no longer be inspected (played, for example) keeps showing its
            # record; the form must not open without the match and save an extra inspection.
            if request.GET.get("new"):
                messages.error(request, error)
            return self._render_readonly(view_date, today, match=recorded)
        if not error and not request.GET.get("new") and self._has_record(view_date, match):
            # A recorded inspection is shown, never re-opened as a form; "New inspection"
            # (?new=1) starts an empty one.
            return self._render_readonly(view_date, today, match=match)
        form_class = build_inspection_form_class(
            self.profile.category, checklist_for_league(self.league, match_key(match))
        )
        if error:
            messages.error(request, error)
        return self._render(form_class(), day=view_date, match=match)

    def _recorded_match(self, code):
        """The match ``code`` names when the robot has an inspection for it, else None."""
        match = find_match(self.tournament, code) if code else None
        if (
            match is None
            or not self.robot.inspections.filter(occasion=match_occasion(match)).exists()
        ):
            return None
        return match

    def _has_record(self, day, match):
        """Whether the page shows the day's records instead of a form. "Before each match"
        without a match: any record of the robot that day, for a match or not."""
        if match is None and self.profile.mode == self.profile.Mode.EVERY_GAME:
            return self.robot.inspections.filter(inspection_date=day).exists()
        return self.day_inspection(day, match) is not None

    def locked_post(self, request, *args, **kwargs):
        match, error = self.requested_match(request.POST.get("match"))
        checklist = checklist_for_league(self.league, match_key(match))
        form = build_inspection_form_class(self.profile.category, checklist)(request.POST)
        today = tournament_today(self.tournament)
        day = self.posted_day(today)
        if error:
            form.add_error(None, error)
        if error or not form.is_valid():
            return self._render(form, status=400, day=day, match=match)
        result = form.cleaned_data["result"]
        conditional = result == Inspection.Result.CONDITIONAL
        with transaction.atomic():
            previous = self.day_inspection(day, match)
            if previous is not None:  # a new inspection starts empty; the audit log keeps the old
                for old in (*previous.conditions.all(), *previous.results.all()):
                    old.delete()  # one by one, so each removal is audited
            defaults = {
                "result": result,
                "notes": form.cleaned_data.get("notes", ""),
                "inspected_by": request.user,
            }
            if checklist is not None:  # what was asked stays as it was, whatever is edited later
                defaults["checklist_version"] = checklist.current_version()
            point = point_for_recording(self.league, match)
            if point is not None:  # the inspection point it was recorded at
                defaults["point"] = point
            defaults.update(cleared_at=None, cleared_by=None, cleared_how="", clear_note="")
            # Set here, not left to auto_now: auditlog compares before auto_now applies, so a
            # new inspection with the same values as the old one would leave no entry.
            defaults["updated_at"] = timezone.now()
            if match is not None:  # one full inspection per robot and match
                inspection, _ = Inspection.objects.update_or_create(
                    robot=self.robot,
                    occasion=match_occasion(match),
                    defaults={**defaults, "inspection_date": day},
                )
            else:
                inspection, _ = Inspection.objects.update_or_create(
                    robot=self.robot, inspection_date=day, occasion="", defaults=defaults
                )
            for crit, values, passed, inputs in form.measurement_rows():
                InspectionResult.objects.update_or_create(
                    inspection=inspection,
                    criterion_key=crit.key,
                    defaults={**values, "passed": passed, "inputs": inputs},
                )
            if conditional:
                sync_conditions(inspection, form.condition_lines())
                clear_if_all_met(inspection, user=request.user)
            # Adopt photos taken earlier today; per-row save() so auditlog sees it.
            day_start, day_end = day_bounds(day, tournament_tz(self.tournament))
            for photo in self.robot.photos.filter(
                inspection__isnull=True, created_at__gte=day_start, created_at__lt=day_end
            ):
                photo.inspection = inspection
                photo.save(update_fields=["inspection"])
        messages.success(request, self._saved_message(inspection))
        # Stay put: inspectors check the robot's photos before moving on (#201).
        return self.redirect_to_robot(
            saved="checklist",
            anchor="checklist",
            match=match.code if match else None,
        )

    def _saved_message(self, inspection):
        message = (
            f"Checklist saved for robot {self.robot.number} ({inspection.get_result_display()}"
        )
        if inspection.result == Inspection.Result.CONDITIONAL:
            conditions = list(inspection.conditions.all())
            open_count = sum(1 for c in conditions if not c.is_met)
            if inspection.cleared_at is not None:
                message += ", cleared"
            else:
                message += f", {open_count} condition{'s' if open_count != 1 else ''} open"
        return message + ")."

    def photo_context(self, day):
        return photo_context(self.robot, day)

    def _render(self, form, status=200, day=None, match=None):
        from soccer.inspection_gate import upcoming_matches

        today = tournament_today(self.tournament)
        day = day or today
        every_game = self.profile.mode == self.profile.Mode.EVERY_GAME
        upcoming = upcoming_matches(self.robot.team) if every_game and day == today else []
        context = self.robot_context(
            form=form,
            pregame_match=match,
            upcoming_matches=upcoming,
            next_match=upcoming[0] if upcoming else None,
            today=day,
            is_past_day=day != today,
            day_entries=self.day_entries(day),
            **self.photo_context(day),
            saved=self.request.GET.get("saved", ""),
            modules=self.robot.modules.order_by("mac_address"),
            unassigned_modules=Module.objects.filter(
                tournament=self.tournament, robot__isnull=True
            ).order_by("mac_address"),
        )
        return render(self.request, self.template_name, context, status=status)

    def _crit_rows(self, inspection, criteria, off):
        results = {r.criterion_key: r for r in inspection.results.all()}
        # An item switched off since still shows its recorded answer.
        criteria = (*criteria, *(c for c in off if c.key in results))
        return [
            {
                "crit": crit,
                "result": results.get(crit.key),
                "choice_label": dict(crit.choices).get(results[crit.key].value_choice, "")
                if crit.kind == CHOICE and crit.key in results
                else "",
                "how": describe_battery(results[crit.key].inputs, results[crit.key].value_number)
                if crit.kind == BATTERY and crit.key in results
                else "",
            }
            for crit in criteria
        ]

    def _compare_choices(self, entries):
        """The checklists the comparison offers: the tournament's (as the Inspection setup page
        offers them), plus a record's own if it was deleted since, each with its label."""
        from inspection.points import checklist_uses, compare_choice_label

        own = {
            e["inspection"].checklist_version.checklist_id
            for e in entries
            if e["inspection"].checklist_version_id
        }
        if not own:
            return []
        choices = list(
            ChecklistTemplate.objects.filter(
                Q(archived=False) | Q(pk__in=own), tournament=self.tournament
            )
        )
        uses = checklist_uses(self.tournament)
        for checklist in choices:
            checklist.compare_label = compare_choice_label(checklist, uses)
        return choices

    def _comparison(self, entry, version, choices=()):
        """Compare definitions only; reading history must never mint a version or evaluate.

        Against the record's own checklist, or the one ``?checklist=`` chooses for the record
        ``?compare=`` opens."""
        own = version.checklist
        entry["compare_open"] = self.request.GET.get("compare") == str(entry["inspection"].pk)
        chosen = self.request.GET.get("checklist") if entry["compare_open"] else None
        checklist = next((c for c in choices if str(c.pk) == chosen), own)
        entry["compare_checklist"] = checklist
        entry["compare_foreign"] = checklist.pk != own.pk
        current = checklist.content()
        latest = checklist.versions.order_by("-number").first()
        number = latest.number if latest else 0
        if latest is None or latest.content_hash != checklist.content_hash():
            number += 1
        entry["current_number"] = number
        rows = {row["crit"].key: row for row in entry["crit_rows"]}
        old = {item["key"]: item for item in version.items if item["active"] or item["key"] in rows}
        new = {item["key"]: item for item in current if item["active"]}
        for key in dict.fromkeys([*old, *new]):
            before, after = old.get(key), new.get(key)
            row = rows.get(key)
            if row is None:
                row = {"crit": before or after, "not_recorded": before is None}
                entry["crit_rows"].append(row)
                row["comparison_only"] = True
            if after is None:
                changes = [f"removed in v{number}"]
            elif before is None:
                changes = [f"added in v{number}", after["label"]]
                if after["limit"] is not None:
                    changes.append(f"limit {after['limit']}")
            else:
                changes = []
                for field in before:
                    if field in {"key", "position", "active"} or before[field] == after[field]:
                        continue
                    if field == "label":
                        changes.append(f'renamed: "{after[field]}"')
                    else:
                        changes.append(f"{field} {before[field]} → {after[field]}")
            row["comparison"] = ", ".join(changes) or "unchanged"

    def _render_readonly(self, view_date, today, match=None):
        entries = self.day_entries(view_date, match)
        recorded = {r.criterion_key for entry in entries for r in entry["inspection"].results.all()}
        criteria = rulebook_criteria(self.profile.category)
        choices = self._compare_choices(entries)
        for entry in entries:
            version = entry["inspection"].checklist_version
            if version is None:  # recorded before checklists were pinned: the rulebook template
                entry["crit_rows"] = self._crit_rows(entry["inspection"], criteria, ())
                entry["notices"] = []
                entry["switched_off"] = []
                continue
            # Recorded against a checklist: its labels as they were, never today's. An item
            # switched off since still shows its recorded answer.
            entry["version"] = version
            entry["crit_rows"] = self._crit_rows(
                entry["inspection"], version.criteria(include=recorded), ()
            )
            entry["notices"] = [
                row for row in version.items if row["kind"] == "notice" and row["active"]
            ]
            entry["switched_off"] = []
            self._comparison(entry, version, choices)
        context = self.robot_context(
            entries=entries,
            compare_choices=choices,
            **self.photo_context(view_date),
            view_date=view_date,
            date_query=f"?date={view_date.isoformat()}",
            is_past=view_date <= today,
            is_today=view_date == today,
            new_inspection_query="?"
            + urlencode({"new": 1, **({"match": match.code} if match else {})}),
            can_start_new=view_date == today
            and not self.tournament.is_archived
            # A played match takes no new inspection: its record shows no button (q39).
            and (match is None or self.requested_match(match.code)[1] is None),
        )
        return render(self.request, "soccer/inspection/robot_readonly.html", context)


class RobotInspectionClearView(TournamentLockedPostMixin, _RobotScopedMixin, View):
    """The soccer committee clears a robot's open Conditional; the note says why."""

    required_caps = Cap.SOCCER_INSPECTION_OVERRIDE

    def locked_post(self, request, *args, **kwargs):
        note = (request.POST.get("clear_note") or "").strip()[:500]
        raw = (request.POST.get("inspection") or "").strip()
        if raw:
            if not re.fullmatch("[0-9]+", raw):
                raise Http404("Inspection not found.")
            inspection = get_object_or_404(self.robot.inspections, pk=int(raw))
        else:
            # Untargeted callers still ask to clear the robot's current conditions.
            block = self.open_conditional()
            inspection = block.inspection if block is not None else None
        if inspection is None:
            messages.info(request, f"Robot {self.robot.number} has no open conditions.")
        elif not inspection.is_open_conditional:
            messages.info(request, "This inspection has no open conditions.")
        elif not note:
            messages.error(request, "Write a note saying why the conditions are cleared.")
        else:
            clear_open_conditional(inspection, user=request.user, note=note)
            messages.success(request, f"Cleared the open conditions of robot {self.robot.number}.")
        next_url = safe_next_url(request)
        return redirect(next_url) if next_url else self.redirect_to_robot()


class RobotRenameView(TournamentLockedPostMixin, _RobotScopedMixin, View):
    """Give a robot a name (shown as "Robot 2 · Striker"); blank removes it."""

    def locked_post(self, request, *args, **kwargs):
        name = " ".join((request.POST.get("name") or "").split())
        if len(name) > Robot._meta.get_field("name").max_length:
            messages.error(request, "That name is too long.")
        else:
            robot = self.robot
            robot.name = name
            robot.save(update_fields=["name"])
            messages.success(
                request,
                f"Robot {robot.number} is now called {name}." if name else "Robot name removed.",
            )
        return self.redirect_to_robot()


class PhotoUploadView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        form = PhotoForm(request.POST, request.FILES)
        if not form.is_valid():
            messages.error(request, f"Could not upload photo: {_form_error_text(form)}")
            return self.redirect_to_robot()
        photo = form.save(commit=False)
        photo.robot = self.robot
        photo.uploaded_by = request.user
        today = tournament_today(self.tournament)
        photo.photo_date = today
        photo.inspection = self.robot.inspections.filter(inspection_date=today).first()
        photo.thumbnail.save(form.thumbnail.name, form.thumbnail, save=False)
        label = photo.get_slot_display()
        try:
            with transaction.atomic():
                if photo.slot in Photo.STANDARD_SLOTS:
                    # A new photo replaces the slot's photo for today; per-row delete() so
                    # auditlog sees it and both files go.
                    for old in self.robot.photos.filter(photo_date=today, slot=photo.slot):
                        old.delete()
                photo.save()
        except IntegrityError:  # two uploads to one slot raced
            messages.error(request, f"Could not save the {label} photo; please try again.")
            return self.redirect_to_robot(anchor=f"photo-{photo.slot}")
        reduced = (
            f" (a reduced copy: the original was over {ROBOT_PHOTO_MAX_BYTES // (1024 * 1024)} MB)"
            if request.POST.get("reduced")
            else ""
        )
        messages.success(request, f"{label} photo saved{reduced}.")
        return self.redirect_to_robot(saved=photo.slot, anchor=f"photo-{photo.slot}")


class PhotoServeView(_RobotScopedMixin, View):
    """Stream a photo behind the inspection gate; MEDIA_URL is not served in production.

    ``?variant=thumb`` serves the thumbnail (the original when there is none yet).
    """

    def get(self, request, *args, **kwargs):
        photo = get_object_or_404(Photo, pk=self.kwargs["photo_pk"], robot=self.robot)
        field = (
            photo.thumbnail
            if request.GET.get("variant") == "thumb" and photo.thumbnail
            else photo.image
        )
        try:
            return FileResponse(field.open("rb"))
        except FileNotFoundError as exc:
            raise Http404("Photo file is missing from storage.") from exc


class PhotoDeleteView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        photo = get_object_or_404(Photo, pk=self.kwargs["photo_pk"], robot=self.robot)
        slot, label = photo.slot, photo.get_slot_display()
        photo.delete()
        messages.success(request, f"{label} photo deleted.")
        return self.redirect_to_robot(anchor=f"photo-{slot}")


def _save_module(module) -> bool:
    """Save, absorbing the duplicate-MAC race the form check cannot catch; False on loss."""
    try:
        with transaction.atomic():
            module.save()
    except IntegrityError:
        return False
    return True


class RobotModuleRegisterView(_RobotScopedMixin, View):
    """Register a new module straight onto the robot: the committee's job, not the desk's."""

    required_caps = Cap.SOCCER_MODULES_MANAGE

    def post(self, request, *args, **kwargs):
        form = ModuleForm(request.POST, tournament=self.tournament)
        if not form.is_valid():
            messages.error(request, f"Could not register module: {_form_error_text(form)}")
            return self.redirect_to_robot()
        module = form.save(commit=False)
        module.tournament = self.tournament
        module.robot = self.robot
        if _save_module(module):
            messages.success(request, f"Module {module.mac_address} registered.")
        else:
            messages.error(request, ModuleForm.DUPLICATE_MAC_ERROR)
        return self.redirect_to_robot()


class RobotModuleAttachView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        module = get_object_or_404(
            Module, pk=request.POST.get("module_pk"), tournament=self.tournament, robot__isnull=True
        )
        module.robot = self.robot
        module.save()
        messages.success(request, f"Module {module.mac_address} assigned.")
        return self.redirect_to_robot()


class RobotModuleDetachView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        module = get_object_or_404(Module, pk=self.kwargs["module_pk"], robot=self.robot)
        module.robot = None
        module.save()
        messages.success(request, f"Module {module.mac_address} detached.")
        return self.redirect_to_robot()


class _ModuleFormView(CapabilityRequiredMixin, View):
    """GET renders ``ModuleForm`` for ``module``; POST saves it, surfacing a duplicate MAC.

    Modules are registered by the soccer committee; inspectors only assign them to robots.
    """

    template_name = None
    required_caps = Cap.SOCCER_MODULES_MANAGE
    capability_sport = Sport.SOCCER
    module = None

    def get_success_url(self):
        return self.url("soccer:inspection_modules")

    def success_message(self, module):
        return "Module saved."

    def render_form(self, data=None):
        form = ModuleForm(data=data, instance=self.module, tournament=self.tournament)
        if data is not None and form.is_valid():
            module = form.save(commit=False)
            module.tournament = self.tournament
            if _save_module(module):
                messages.success(self.request, self.success_message(module))
                return redirect(self.get_success_url())
            form.add_error("mac_address", ModuleForm.DUPLICATE_MAC_ERROR)
        return render(
            self.request,
            self.template_name,
            self.get_context_data(form=form),
            status=200 if data is None else 400,
        )

    def get(self, request, *args, **kwargs):
        return self.render_form()

    def post(self, request, *args, **kwargs):
        return self.render_form(request.POST)


class ModuleRegistryView(_ModuleFormView):
    """The registry, the Modules tab of the inspection hub: inspectors read it, the committee
    registers and edits."""

    template_name = "soccer/inspection/modules.html"
    required_caps = {"GET": Cap.SOCCER_INSPECT, "POST": Cap.SOCCER_MODULES_MANAGE}

    def get_context_data(self, **kwargs):
        modules = Module.objects.filter(tournament=self.tournament).select_related(
            "robot__team", "team"
        )
        sport = self.request.GET.get("sport", "")
        tabs = tab_bar(
            self.request,
            self.tournament,
            self.staff,
            sport if sport in League.Type.values else "",
            "modules",
        )
        return super().get_context_data(modules=modules, tabs=tabs, **kwargs)


class ModuleEditView(FormPageMixin, _ModuleFormView):
    """Edit a module's MAC / type / label; ``?next=`` (validated) returns to the opener."""

    template_name = "soccer/inspection/module_edit.html"
    submit_label = "Save"

    @cached_property
    def module(self):
        return get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament)

    def get_form_title(self):
        return f"Edit module {self.module.mac_address}"

    def get_success_url(self):
        return safe_next_url(self.request) or self.url("soccer:inspection_modules")

    def success_message(self, module):
        return f"Module {module.mac_address} updated."

    def get_context_data(self, **kwargs):
        return super().get_context_data(next_url=safe_next_url(self.request), **kwargs)


class ModuleDeleteView(CapabilityRequiredMixin, View):
    required_caps = Cap.SOCCER_MODULES_MANAGE
    capability_sport = Sport.SOCCER

    def post(self, request, *args, **kwargs):
        get_object_or_404(Module, pk=self.kwargs["pk"], tournament=self.tournament).delete()
        messages.success(request, "Module deleted.")
        return redirect(self.url("soccer:inspection_modules"))
