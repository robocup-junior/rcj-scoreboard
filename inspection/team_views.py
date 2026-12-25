"""The team inspection page, for every sport: the team's robots, the team photo and robot photos,
the history of recorded inspections (read-only once recorded) and the form for a new inspection.

``/t/<slug>/inspection/teams/<team_pk>/`` shows all the team's robots side by side (status per
point, slot photos, New inspection); choosing one opens its form: ``?robot=N&new=1``
(``&occasion=<key>`` for one match or run). ``?robot=N&inspection=<pk>`` is a recorded
inspection. Soccer-only parts (modules) come from the sport's hooks. A caller sees only the
teams of the sports where they hold ``inspection.record``.
"""

import datetime
from functools import cached_property

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.formats import date_format
from django.views.generic import TemplateView, View

from core.archive_views import TournamentLockedPostMixin
from core.concurrency import Stale, posted_token_matches, snapshot_token
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin
from core.models import Team, tournament_tz
from core.roles import Cap
from core.web.nav import safe_next_url
from inspection.forms import InspectionForm
from inspection.models import (
    Inspection,
    InspectionCondition,
    InspectionPoint,
    Robot,
)
from inspection.nav import HUB_SPORTS, team_url
from inspection.photo_slots import (
    league_plan,
    missing_required,
    numbered,
    photo_context,
    plan_of,
    slot_blocks,
)
from inspection.photos import ROBOT_PHOTO_MAX_BYTES
from inspection.points import points_for
from inspection.record import record_entry
from inspection.recording import record
from inspection.rules import (
    NEWEST_FIRST,
    Need,
    attach_occasion_starts,
    day_clearances,
    worst_status,
)
from inspection.service import mint_robots, tournament_today
from inspection.sports import hooks_for
from inspection.status import point_statuses

STATUS_WORDS = {
    "ok": "Passed",
    "conditional": "Conditional",
    "failed": "Failed",
    "missing": "Not inspected",
}

# An inspection at a "before each" point made for no match or run: it counts for none.
EXTRA_INSPECTION = "Extra inspection"


def scoped_robot(tournament, team, profile, raw) -> Robot:
    """Robot ``raw`` of ``team`` within the profile's robots per team; anything else 404s.
    An archived tournament is read-only: a GET must not insert rows either."""
    number = parse_pk(raw)
    if number is None or not 1 <= number <= profile.robots_per_team:
        raise Http404("No such robot in this league's inspection setup.")
    if tournament.is_archived:
        return get_object_or_404(Robot, team=team, number=number)
    robot, _ = Robot.objects.get_or_create(team=team, number=number)
    return robot


def name_token(robot) -> str:
    """The conflict token of the Rename form: the name the page showed."""
    return snapshot_token(robot, robot.name)


class TeamMixin(CapabilityRequiredMixin):
    """Resolve the URL's team and gate on ``inspection.record`` in the team's league, so an
    inspector of one sport is refused (403) the teams of another."""

    required_caps = Cap.INSPECTION_RECORD

    @cached_property
    def team(self) -> Team:
        team = get_object_or_404(
            Team.objects.select_related("league__tournament"),
            pk=self.kwargs["team_pk"],
            league__tournament=self.tournament,
        )
        if team.league.league_type not in HUB_SPORTS:
            raise Http404("This sport has no robot inspection.")
        return team

    @cached_property
    def league(self):
        return self.team.league

    def capability_league(self):
        return self.league

    @cached_property
    def kind(self):
        """What the league's sport plays on (``OccasionKind``)."""
        return hooks_for(self.league.league_type)

    def scope_context(self) -> dict:
        return {**super().scope_context(), "league": self.league, "team": self.team}

    @cached_property
    def profile(self):
        self.require_inspection()
        return self.league.inspection_setup

    def require_inspection(self) -> None:
        """An inspection is recorded, and a photo written, only while the league has an
        inspection setup: with none left the team page and its photos stay viewable,
        read-only (``records_only``), and a write 404s."""
        if getattr(self.league, "inspection_setup", None) is None:
            raise Http404("League is not inspectable.")

    @cached_property
    def records_only(self) -> bool:
        """The league has no inspection any more (its last point was removed, or its checklist
        deleted with "No inspections") but the team has recorded inspections: the team page
        and those records stay viewable, read-only. Recording still needs ``profile``."""
        return (
            getattr(self.league, "inspection_setup", None) is None
            and Inspection.objects.filter(robot__team=self.team).exists()
        )

    @cached_property
    def single(self) -> bool:
        if self.records_only:
            return Robot.objects.filter(team=self.team).count() == 1
        return self.profile.robots_per_team == 1

    @cached_property
    def plan(self):
        """What the league's checklists ask to be photographed."""
        return league_plan(self.league)

    @cached_property
    def point_list(self):
        return points_for(self.league)

    @cached_property
    def standing_points(self):
        """The league's points that are not "before each": a generic inspection is recorded at
        one of them. Without any an inspection is only counted for an occasion."""
        return [p for p in self.point_list if p.moment != InspectionPoint.Moment.BEFORE_EACH]

    @cached_property
    def before_each_point(self):
        """The league's first "before each" point: an occasion's inspection is recorded there,
        and so is an Extra inspection (one without an occasion, which counts for none)."""
        return next(
            (p for p in self.point_list if p.moment == InspectionPoint.Moment.BEFORE_EACH), None
        )

    def recording_point(self, key, raw=None):
        """The point an inspection is recorded at: for an occasion (``key``) the league's
        "before each" point; else the point named by ``raw`` (its id; the "before each" one
        records an Extra inspection), or the only standing point the league has. ``None`` when
        ``raw`` names no active point or none was chosen among several."""
        if key:
            return self.before_each_point
        if raw:
            pk = parse_pk(raw)
            points = [*self.standing_points, self.before_each_point]
            return next((p for p in points if p is not None and p.pk == pk), None)
        return self.standing_points[0] if len(self.standing_points) == 1 else None

    def posted_robot(self) -> Robot:
        """The robot a POST is about: ``robot`` in the form, else in the URL."""
        return self.robot_for(self.request.POST.get("robot") or self.request.GET.get("robot"))

    def robot_for(self, raw) -> Robot:
        return scoped_robot(self.tournament, self.team, self.profile, raw)

    @cached_property
    def clearance(self):
        today = tournament_today(self.tournament)
        return day_clearances([self.team], self.profile, today)[self.team.pk]

    def robot_words(self, robot) -> str:
        return "the robot" if self.single else f"robot {robot.number}"

    def redirect_to_team(self, robot=None, **query):
        return redirect(
            team_url(self.tournament.slug, self.team, robot.number if robot else None, **query)
        )


class TeamView(TournamentLockedPostMixin, TeamMixin, TemplateView):
    """The team page, a recorded inspection, the form for a new one; POST records it."""

    template_name = "inspection/team.html"

    # -- reading --------------------------------------------------------------------------

    def get(self, request, *args, **kwargs):
        raw = request.GET.get("robot")
        if raw is None:
            return self.overview()
        if self.records_only:  # only the recorded inspections: nothing new is recorded
            robot = get_object_or_404(Robot, team=self.team, number=parse_pk(raw) or 0)
        else:
            robot = self.robot_for(raw)
        if request.GET.get("inspection"):
            return self.record_page(robot, parse_pk(request.GET["inspection"]))
        if self.records_only or not request.GET.get("new"):
            return self.overview()
        key = request.GET.get("occasion", "")
        point = self.recording_point(key, request.GET.get("point"))
        if not key and point is None:
            return self.point_missing(robot)
        error = self.kind.occasion_error(robot, self.profile, key) if key else None
        if error:
            messages.error(request, error)
            # A match that can no longer be inspected keeps showing its record.
            recorded = robot.inspections.filter(occasion=key).first()
            return self.overview() if recorded is None else self.record_page(robot, recorded.pk)
        return self.form_page(self.form(point), robot, key, point)

    def form(self, point, data=None):
        """The form of ``point``'s checklist; of the league's rulebook category while an
        occasion has no point to read it from."""
        if point is None:
            return InspectionForm(data, category=self.profile.category)
        return InspectionForm(data, checklist=point.checklist)

    def entry_label(self, inspection, *, full=False) -> str:
        """What a record is called: "Before match #3" when made for an occasion (``full``: with
        the teams, "Before match #3 (Alpha vs Bravo)"); "Extra inspection" when made at a
        "before each" point without one; else its point's name."""
        if inspection.occasion:
            key = inspection.occasion
            words = (
                self.kind.occasion_heading(key, self.tournament)
                if full
                else self.kind.occasion_label(key)
            )
            return f"Before {words}" if words else "Before an earlier occasion"
        if inspection.is_extra:
            return EXTRA_INSPECTION
        return inspection.point.name if inspection.point_id else "Inspection"

    def occasions(self, robot, today):
        """The occasions the robot can still be inspected for and has not passed: today's, then
        the next one when it is later than today. A failed or open record stays offered, for the
        inspection after the repair."""
        if self.before_each_point is None:
            return []
        found = self.kind.occasions_on([self.team], today)
        upcoming = self.next_occasion
        if upcoming is not None and all(o.key != upcoming.key for o in found):
            found.append(upcoming.dated(today, tournament_tz(self.tournament)))
        done = set(
            robot.inspections.exclude(occasion="")
            .filter(
                Q(result=Inspection.Result.PASS)
                | Q(result=Inspection.Result.CONDITIONAL, cleared_at__isnull=False)
            )
            .values_list("occasion", flat=True)
        )
        return [
            occasion
            for occasion in found
            if occasion.key not in done
            and not self.kind.occasion_error(robot, self.profile, occasion.key)
        ]

    @cached_property
    def next_occasion(self):
        return self.kind.next_occasion(self.team, timezone.now())

    def point_missing(self, robot):
        """No point chosen for a standing inspection: a league with only "before each" points
        goes to the next occasion, else the inspector is asked to choose."""
        if not self.standing_points:
            return self.occasion_redirect(robot)
        messages.error(self.request, "Choose the inspection point first.")
        return self.redirect_to_team(robot)

    def occasion_redirect(self, robot):
        """A league that inspects only before each match or run has no inspection without an
        occasion: go to the next one, or say there is none."""
        if self.next_occasion is None:
            messages.error(self.request, "There is no upcoming match or run to inspect for.")
            return self.redirect_to_team(robot)
        return self.redirect_to_team(robot, new=1, occasion=self.next_occasion.key)

    def new_links(self, robot):
        """The buttons for an inspection not made for an occasion, as ``[{"text", "url",
        "primary"}]``: New inspection per standing point (named by the point when there is a
        choice), then Extra inspection when the league has a "before each" point. Extra is never
        the default: an occasion's own inspection is "Inspect for this match" (``occasions``)."""
        slug = self.tournament.slug
        named = len(self.standing_points) > 1 or self.before_each_point is not None
        links = [
            {
                "text": f"New inspection: {p.name}" if named else "New inspection",
                "url": team_url(slug, self.team, robot.number, new=1, point=p.pk),
                "primary": True,
            }
            for p in self.standing_points
        ]
        if self.before_each_point is not None:
            url = team_url(slug, self.team, robot.number, new=1, point=self.before_each_point.pk)
            links.append({"text": EXTRA_INSPECTION, "url": url, "primary": False})
        return links

    def section(self, request, robot, clearance, today):
        """One robot's card. ``clearance`` is ``None`` for ``records_only``: then the card
        shows the robot's photos and recorded inspections, and nothing to do."""
        history = list(
            robot.inspections.select_related("point", "inspected_by", "checklist_version").order_by(
                *NEWEST_FIRST
            )
        )
        attach_occasion_starts(history)
        todays = next((i for i in history if i.inspection_date == today), None)
        plan = plan_of(todays, self.plan)  # a recorded inspection keeps the slots it asked
        blocks, other = slot_blocks(robot, plan.slots)
        statuses = point_statuses(self.point_list, history, today, self.next_occasion)
        points = [
            {"point": point, "status": status, "text": STATUS_WORDS[status]}
            for point, status in zip(self.point_list, statuses, strict=True)
        ]
        # The worst of its points, as the hub shows it.
        live = clearance is not None
        status = worst_status(statuses) if live else "missing"
        status_text = STATUS_WORDS[status] if live else "No inspections"
        # The robot's clearance when its latest inspection is an open Conditional (any day).
        open_block = None
        if live and Need.CONDITIONS in clearance.robots[robot.number - 1].needs:
            open_block = clearance.robots[robot.number - 1]
        # Every condition of the robot's earlier records and the ones a re-save replaced; the
        # open Conditional's current conditions are shown above them.
        past = InspectionCondition.objects.filter(inspection__robot=robot)
        if open_block is not None:
            past = past.exclude(inspection=open_block.inspection, replaced_at__isnull=True)
        past_conditions = past.select_related("met_by", "inspection__robot__team__league").order_by(
            "-inspection__inspection_date",
            "-inspection__created_at",
            "-inspection_id",
            "position",
            "id",
        )
        return {
            "robot": robot,
            "name_token": name_token(robot),
            "anchor": f"robot-{robot.number}",
            "words": self.robot_words(robot),
            "heading": "The robot"
            if self.single
            else f"Robot {robot.number}" + (f" · {robot.name}" if robot.name else ""),
            "status": status,
            "status_text": status_text,
            "points": points,
            "open_block": open_block,
            "past_conditions": list(past_conditions),
            "history": [
                {"inspection": i, "label": self.entry_label(i), "today": i.inspection_date == today}
                for i in history
            ],
            "slot_blocks": blocks,
            "other_photos": other,
            "team_photo": plan.team_photo,
            "other_label": "Other photos"
            if plan.slots
            else ("Photo of the robot" if self.single else f"Photo of robot {robot.number}"),
            "occasions": self.occasions(robot, today) if live else [],
            "extras": self.kind.robot_extras(request, robot) if live else "",
            "new_links": self.new_links(robot) if live else [],
            "occasion_url": team_url(self.tournament.slug, self.team, robot.number, new=1),
            "occasion_title": f"Inspection before a {self.kind.noun}",
            "occasion_action": f"Inspect for this {self.kind.noun}",
        }

    def team_photos(self):
        return photo_context(self.team.inspection_photos.order_by("-created_at", "-pk"))

    def common_context(self, **kwargs):
        today = tournament_today(self.tournament)
        return self.get_context_data(
            single=self.single,
            can_clear=self.holds(Cap.INSPECTION_OVERRIDE) and not self.records_only,
            can_write=not self.tournament.is_archived and not self.records_only,
            photo_max_bytes=ROBOT_PHOTO_MAX_BYTES,
            photo_max_mb=ROBOT_PHOTO_MAX_BYTES // (1024 * 1024),
            today=today,
            scripts=self.kind.page_scripts,
            **kwargs,
        )

    def overview(self):
        today = tournament_today(self.tournament)
        if self.records_only:  # the robots with records; none is minted
            robots = Robot.objects.filter(team=self.team, inspections__isnull=False).distinct()
            clearance = None
        else:
            if not self.tournament.is_archived:
                mint_robots([self.team], self.profile)
            robots = Robot.objects.filter(team=self.team, number__lte=self.profile.robots_per_team)
            clearance = self.clearance
        sections = [
            self.section(self.request, robot, clearance, today)
            for robot in robots.order_by("number")
        ]
        context = self.common_context(
            sections=sections,
            team_photos=self.team_photos()
            if any(s["team_photo"] for s in sections) or (not sections and self.plan.team_photo)
            else None,
        )
        return render(self.request, self.template_name, context)

    def record_page(self, robot, pk):
        """A recorded inspection, read-only, with Compare (also for ``records_only``)."""
        inspection = get_object_or_404(
            robot.inspections.select_related(
                "point", "inspected_by", "cleared_by", "checklist_version__checklist"
            ),
            pk=pk or 0,
        )
        entry, choices = record_entry(inspection, self.tournament, self.request.GET)
        entry["label"] = self.entry_label(inspection, full=True)
        entry["title"] = f"{entry['label']} · {date_format(inspection.inspection_date, 'j M Y')}"
        context = self.common_context(
            robot=robot,
            words=self.robot_words(robot),
            entry=entry,
            photos=numbered(list(inspection.photos.all()), robot),
            compare_choices=choices,
            back_url=team_url(self.tournament.slug, self.team, robot.number),
            record_url=team_url(
                self.tournament.slug, self.team, robot.number, inspection=inspection.pk
            ),
        )
        return render(self.request, "inspection/team_record.html", context)

    def form_page(self, form, robot, key, point, status=200):
        day = tournament_today(self.tournament)
        checklist = point.checklist if point is not None else None
        slots = checklist.photo_slots if checklist else []
        blocks, other = slot_blocks(robot, slots, day)
        context = self.common_context(
            form=form,
            robot=robot,
            words=self.robot_words(robot),
            occasion=key,
            point=point,
            occasion_words=self.kind.occasion_heading(key, self.tournament) if key else "",
            extra_note=f"Extra inspection: it does not count for a {self.kind.noun}."
            if not key and point is not None and point == self.before_each_point
            else "",
            slot_blocks=blocks,
            other_photos=other,
            other_label="Other photos" if slots else f"Photos of {self.robot_words(robot)}",
            team_photos=self.team_photos() if checklist and checklist.team_photo else None,
            back_url=team_url(self.tournament.slug, self.team, robot.number),
        )
        return render(self.request, "inspection/team_form.html", context, status=status)

    # -- recording ------------------------------------------------------------------------

    def posted_day(self, today):
        """The day a POST is about: always today. An inspection of another day is never changed."""
        try:
            day = datetime.date.fromisoformat(self.request.POST.get("date") or "")
        except ValueError:
            day = today
        if day != today:
            raise PermissionDenied("An inspection of an earlier day cannot be changed.")
        return day

    def locked_post(self, request, *args, **kwargs):
        robot = self.posted_robot()
        key = request.POST.get("occasion", "")
        point = self.recording_point(key, request.POST.get("point"))
        if not key and point is None:
            return self.point_missing(robot)
        error = self.kind.occasion_error(robot, self.profile, key) if key else None
        form = self.form(point, request.POST)
        day = self.posted_day(tournament_today(self.tournament))
        valid = form.is_valid()
        if error:
            form.add_error(None, error)
        # No error means a point: an occasion needs a "before each" point (occasion_error).
        missing = missing_required(robot, point.checklist, day) if valid and not error else []
        if missing:
            form.add_error(None, f"Add the required photos first: {', '.join(missing)}.")
        if error or form.errors:
            return self.form_page(form, robot, key, point, status=400)
        inspection = record(robot, point, form, occasion=key, day=day, user=request.user)
        outcome = inspection.get_result_display()
        if inspection.result == Inspection.Result.CONDITIONAL:
            count = len(form.condition_lines())
            outcome += f", {count} condition{'s' if count != 1 else ''} open"
        messages.success(request, f"Checklist saved for {self.robot_words(robot)} ({outcome}).")
        return self.redirect_to_team(robot, inspection=inspection.pk)


class RobotClearView(TournamentLockedPostMixin, TeamMixin, View):
    """The committee clears a robot's open Conditional; the note says why."""

    required_caps = Cap.INSPECTION_OVERRIDE

    def locked_post(self, request, *args, **kwargs):
        robot = self.posted_robot()
        note = (request.POST.get("clear_note") or "").strip()[:500]
        inspection = get_object_or_404(
            robot.inspections, pk=parse_pk(request.POST.get("inspection")) or 0
        )
        words = self.robot_words(robot)
        if not inspection.is_open_conditional:
            messages.info(request, "This inspection has no open conditions.")
        elif not note:
            messages.error(request, "Write a note saying why the conditions are cleared.")
        else:
            inspection.clear(Inspection.ClearedHow.COMMITTEE, user=request.user, note=note)
            messages.success(request, f"Cleared the open conditions of {words}.")
        next_url = safe_next_url(request)
        return redirect(next_url) if next_url else self.redirect_to_team(robot)


class RobotRenameView(TournamentLockedPostMixin, TeamMixin, View):
    """Give a robot a name (shown as "Robot 2 · Striker"); blank removes it."""

    def locked_post(self, request, *args, **kwargs):
        robot = self.posted_robot()
        name = " ".join((request.POST.get("name") or "").split())
        if not posted_token_matches(name_token(robot), request.POST):
            return render(
                request,
                "crud/conflict.html",
                {
                    "error": Stale(robot),
                    "settings": {"Robot name": name},
                    "latest_url": team_url(self.tournament.slug, self.team, robot.number),
                },
                status=409,
            )
        if len(name) > Robot._meta.get_field("name").max_length:
            messages.error(request, "That name is too long.")
        else:
            robot.name = name
            robot.save(update_fields=["name"])
            words = self.robot_words(robot).capitalize()
            messages.success(
                request,
                f"{words} is now called {name}." if name else "Robot name removed.",
            )
        return self.redirect_to_team(robot)
