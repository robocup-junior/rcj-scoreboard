"""Occasions: the matches and runs a robot is inspected before.

``inspection.rules`` knows robots, days and occasion keys; a sport turns its own rows into
occasions here. One ``OccasionKind`` per sport (soccer: matches, ``match:<pk>``; rescue: runs,
``run:<pk>``) says what it plays on (model, prefix, noun, start field, statuses) and which
teams each row puts in front of the gate; the key build and parse, the local date, the
clearance loop, the blocks, confirming conditions, the occasions of a day, the audit marker
and the deletion of a row's inspections are written once, here. A sport's ``LeagueApp``
names its kind (``inspection.sports``); ``inspection`` never imports a sport.
"""

from __future__ import annotations

import datetime
from collections.abc import Collection

from django.contrib import messages
from django.db.models import F, Q
from django.db.models.signals import pre_delete
from django.utils import timezone

from core.ids import parse_pk, parse_pks
from core.models import tournament_tz
from inspection.models import Inspection, LeagueInspection
from inspection.rules import Need, Request, occasion_clearances
from inspection.service import day_bounds, tournament_today
from inspection.sports import Occasion, SportDefaults


class OccasionKind:
    """What a sport plays on, and the gate on it. Subclass per sport; the class attributes and
    the few methods marked "sport" are all it writes. The class itself stands for a sport
    without inspection: no key names an occasion of it."""

    sport: str  # the ``League.league_type`` value
    model: type  # the row an occasion is (Match, RescueRun)
    noun: str = "occasion"  # "match" / "run": the key prefix, the words in messages
    start_field: str  # the model's start time ("scheduled_start", "start_time")
    open_statuses: tuple  # statuses that can still be played (and so be gated)
    reported_statuses: Collection  # statuses of a result that stands
    cancelled_status: str | None = None  # a status that takes the row off the schedule, if any
    order_tail: tuple = ("pk",)  # tie-breakers after the start time
    select: tuple = ("stage__league__tournament",)
    noun_plural: str  # "matches" / "runs"
    pregame_word: str = "pre-game"  # "pre-game inspection" / "pre-run inspection"
    panel_id: str  # the gate panel's DOM id
    panel_title: str

    names_single_robot = False  # with one robot per team messages say "the robot"
    view_prefixes: tuple = ()  # view-name prefixes of the sport's other inspection pages
    page_scripts: tuple = ()  # static scripts the sport's robot panel needs
    has_scan = False  # whether the sport reads module QR codes (``scan``)

    # --- the sport writes these ------------------------------------------------------------

    defaults = SportDefaults(2, "block")  # what a league of the sport starts with

    team_fields: tuple  # the row's team columns ("home_team", "away_team" / "team")

    def team_q(self, team_ids):
        """A ``Q`` for the rows any of ``team_ids`` takes part in."""
        q = Q()
        for name in self.team_fields:
            q |= Q(**{f"{name}__in": team_ids})
        return q

    def team_ids(self, obj) -> list[int]:
        """The ids of the teams ``obj`` puts in front of the gate."""
        return [tid for name in self.team_fields if (tid := getattr(obj, f"{name}_id")) is not None]

    def queryset(self):
        """The rows that can be occasions at all (soccer: no byes)."""
        return self.model.objects.all()

    def entries(self, obj):
        """``(key, team, side)`` for each team of ``obj`` the gate asks about: the key is
        ``(obj.pk, side)`` (side ``""`` when there is only one team)."""
        raise NotImplementedError

    def label(self, obj) -> str:
        """The words for ``obj`` ("match 14", "run 2")."""
        raise NotImplementedError

    def labels(self, objs) -> dict[int, str]:
        """``{obj.pk: label}`` for many rows; a sport whose label needs queries overrides this
        to ask once for all of them."""
        return {obj.pk: self.label(obj) for obj in objs}

    def heading(self, obj) -> str:
        """The words a record or form for ``obj`` is headed with, after "Before ". The label,
        unless the sport names more (soccer adds the teams: "match #14 (Alpha vs Bravo)")."""
        return self.label(obj)

    def code(self, obj) -> str:
        """The short code the activity log shows for ``obj``."""
        raise NotImplementedError

    def error(self, robot, setup, obj) -> str | None:
        """Why a full inspection cannot be recorded for ``obj`` (None when it can): the league
        inspects before every occasion and this is one still to be played by the robot's team, with
        the robot fielded. Registering ahead of a later one is allowed (a deliberate choice); it is
        never done by default."""
        if setup.mode != setup.Mode.EVERY_GAME:
            return f"This league does not inspect before every {self.noun}."
        # Checked before anything that names the row: the key may be another tournament's.
        if robot.team_id not in self.team_ids(obj):
            return f"That is not a {self.noun} of this team."
        if not self.is_open(obj):
            return self.not_upcoming(obj)
        if obj.stage.league_id != robot.team.league_id or robot.number > setup.robots_per_team:
            return f"This robot does not play that {self.noun}."
        return None

    def not_upcoming(self, obj) -> str:
        return f"That is not an upcoming {self.noun}."

    def before_each_warning(self, league) -> str | None:
        """What to tell the organizer who adds a "before each" point to ``league`` (how many of
        today's occasions it puts in front of the desk); None when there is nothing to say."""
        raise NotImplementedError

    def confirm_url(self, obj) -> str:
        """Where the panel posts the conditions to confirm."""
        raise NotImplementedError

    def block_pill(self, block) -> tuple[str, str]:
        """``(css class, text)`` of a block in the panel header."""
        raise NotImplementedError

    def block_intro(self, block) -> str:
        """What the panel says before a block's robots (empty: nothing)."""
        return ""

    def robot_line(self, block, robot) -> tuple[str, str, str]:
        """``(headline, tail, tail css class)`` of a robot that is not cleared."""
        raise NotImplementedError

    def inspect_label(self, robot) -> str:
        """The label of the button to inspect ``robot`` for this occasion now."""
        raise NotImplementedError

    def clear_prompt(self, robot) -> str:
        """The placeholder of the committee's "why clear" field."""
        raise NotImplementedError

    other_link_label = ""  # a link to the team page for a robot that cannot be inspected now

    def can_confirm(self, caps) -> bool:
        """Whether the viewer sees the button that confirms conditions (the view still decides
        whether the post is allowed)."""
        from core.roles import Cap

        return bool({Cap.INSPECTION_RECORD, Cap.INSPECTION_OVERRIDE} & set(caps))

    def clear_next(self, obj) -> str | None:
        """Where the committee's Clear form returns to (None: the page that shows the panel)."""
        return None

    # --- sport-neutral hooks with defaults -------------------------------------------------

    def surplus_robots_url(self, league) -> str | None:
        """Where robots above a league's lowered robots per team can be removed, if anywhere."""
        return None

    def robot_extras(self, request, robot) -> str:
        """HTML of the sport's own panel for ``robot`` on the team page; none by default."""
        return ""

    def scan(self, tournament, raw: str, staff):
        """``(robot, "")`` for a module code (scanned or typed), or ``(None, why not)``."""
        return None, "This sport does not read module codes."

    def is_next(self, obj, now: datetime.datetime) -> bool:
        """Whether ``obj`` can be the team's next occasion."""
        return True

    # --- keys, dates -----------------------------------------------------------------------

    @property
    def prefix(self) -> str:
        return f"{self.noun}:"

    def key(self, obj) -> str:
        """The occasion key a full inspection before ``obj`` is recorded under."""
        return f"{self.prefix}{obj.pk}"

    def pk(self, key: str) -> int | None:
        """The row an occasion key names; None for any other key."""
        if not key.startswith(self.prefix):
            return None
        return parse_pk(key[len(self.prefix) :])

    def get(self, key: str):
        """The row an occasion key names (with its stage and tournament), or None."""
        pk = self.pk(key)
        if pk is None:
            return None
        return self.model.objects.select_related(*self.select).filter(pk=pk).first()

    def start(self, obj) -> datetime.datetime | None:
        return getattr(obj, self.start_field)

    def date(self, obj, today: datetime.date) -> datetime.date:
        """The occasion's local date, or ``today`` when it has no start time."""
        start = self.start(obj)
        if start is None:
            return today
        return start.astimezone(tournament_tz(obj.stage.league.tournament)).date()

    def is_open(self, obj) -> bool:
        return obj.status in self.open_statuses

    def open_keys(self, keys) -> set[str]:
        """Those of ``keys`` whose row can still be played (and so inspected for), in one
        query."""
        pks = {pk for pk in map(self.pk, keys) if pk is not None}
        if not pks:
            return set()
        found = self.queryset().filter(pk__in=pks, status__in=self.open_statuses)
        return {f"{self.prefix}{pk}" for pk in found.values_list("pk", flat=True)}

    # --- the gate --------------------------------------------------------------------------

    def clearances(self, objs, *, today=None, profile=None, points=None) -> dict:
        """``{(obj.pk, side): TeamClearance}`` for the rows' teams the gate asks about.

        The date is the occasion's local date (today when unscheduled). Rows need
        ``stage__league__tournament`` and their teams loaded. ``profile`` (unsaved is fine)
        replaces the saved setup of their league and ``points`` (unsaved is fine) its active
        inspection points, for asking what another setup would require.
        """
        entries = [(obj, entry) for obj in objs for entry in self.entries(obj)]
        if not entries:
            return {}
        league_ids = {obj.stage.league_id for obj, _ in entries}
        if profile is not None:
            profiles = {league_id: profile for league_id in league_ids}
        else:
            profiles = {
                p.league_id: p for p in LeagueInspection.objects.filter(league_id__in=league_ids)
            }
        todays = {}
        requests = []
        for obj, (key, team, side) in entries:
            tournament = obj.stage.league.tournament
            if tournament.pk not in todays:
                todays[tournament.pk] = today or tournament_today(tournament)
            requests.append(
                Request(
                    key,
                    team,
                    profiles.get(obj.stage.league_id),
                    self.date(obj, todays[tournament.pk]),
                    side,
                    Occasion(self.key(obj), self.start(obj)),
                    points,
                    self.noun,
                    self.names_single_robot,
                )
            )
        return occasion_clearances(requests)

    def blocks(self, objs, *, clearances=None) -> dict:
        """``{obj.pk: [TeamClearance, ...]}``: for each still playable row the teams with a robot
        that may not play (``TeamClearance.blocked`` says whether the whole team cannot).

        A row that was played, forfeited or cancelled is over, and a forfeit or withdrawal is
        never blocked. ``clearances``: the rows' ``clearances()`` when the caller already has
        them, so the resolver does not run twice.
        """
        out = {}
        playable = [obj for obj in objs if self.is_open(obj)]
        if clearances is None:
            clearances = self.clearances(playable)
        open_ids = {obj.pk for obj in playable}
        for (obj_id, _side), clearance in clearances.items():
            if obj_id in open_ids and clearance.cant_play:
                out.setdefault(obj_id, []).append(clearance)
        return out

    def block(self, obj, *, clearances=None) -> list:
        """The ``TeamClearance``s of one row with robots that may not play (``[]``: all may)."""
        return self.blocks([obj], clearances=clearances).get(obj.pk, [])

    def confirm_conditions(self, obj, condition_ids, *, user, via) -> int:
        """Mark the row's open conditions in ``condition_ids`` as met; the count newly
        confirmed. Only conditions of this row's teams (their robots' open Conditionals) can be
        confirmed; other ids are ignored. An inspection whose conditions are now all met is
        cleared. The caller holds ``lock_tournament``, so a concurrent clear or inspection is
        seen."""
        wanted = {int(pk) for pk in condition_ids}
        now = timezone.now()
        confirmed, touched = 0, {}
        for clearance in self.block(obj):
            for robot in clearance.robots:
                if Need.CONDITIONS not in robot.needs:
                    continue
                for condition in robot.open_conditions:
                    if condition.pk in wanted and not condition.is_met:
                        condition.met_at, condition.met_by = now, user
                        condition.met_occasion, condition.met_via = self.key(obj), via
                        condition.save(
                            update_fields=["met_at", "met_by", "met_occasion", "met_via"]
                        )
                        confirmed += 1
                        touched[robot.inspection.pk] = robot.inspection
        for inspection in touched.values():
            if not inspection.current_conditions().filter(met_at__isnull=True).exists():
                inspection.clear(Inspection.ClearedHow.CONDITIONS_MET, user=user)
        return confirmed

    def confirm_posted(self, request, obj) -> None:
        """Confirm the ticked ``condition`` ids of the panel's form for ``obj`` and tell the
        user. Only before the occasion is played; the caller has checked who may, holds
        ``lock_tournament`` and redirects afterwards."""
        ids = parse_pks(request.POST.getlist("condition"))
        if not self.is_open(obj):
            messages.error(
                request, f"Conditions can only be confirmed before the {self.noun} is played."
            )
        elif not ids:
            messages.error(request, "Tick the conditions that have been met.")
        else:
            confirmed = self.confirm_conditions(obj, ids, user=request.user, via="web")
            noun = "condition" if confirmed == 1 else "conditions"
            messages.success(request, f"Confirmed {confirmed} {noun}.")

    def panel(self, obj, caps, *, next_url: str) -> dict:
        """Template context of the gate panel of ``obj`` (``inspection/_gate_panel.html``).
        ``caps`` are the viewer's capabilities in the league."""
        from core.roles import Cap

        blocks = self.block(obj)
        can_inspect = Cap.INSPECTION_RECORD in caps
        rows = []
        for block in blocks:
            robots = []
            for robot in block.cant_play:
                headline, tail, tail_class = self.robot_line(block, robot)
                robots.append(
                    {
                        "robot": robot,
                        "headline": headline,
                        "tail": tail,
                        "tail_class": tail_class,
                        "inspect_now": robot.status == "pregame" and can_inspect,
                        "inspect_label": self.inspect_label(robot),
                        "clear_prompt": self.clear_prompt(robot),
                    }
                )
            pill_class, pill_text = self.block_pill(block)
            rows.append(
                {
                    "block": block,
                    "pill_class": pill_class,
                    "pill_text": pill_text,
                    "intro": self.block_intro(block),
                    "robots": robots,
                }
            )
        return {
            "inspection_blocked": any(b.blocked for b in blocks),
            "gate": {
                "id": self.panel_id,
                "title": self.panel_title,
                "rows": rows,
                "occasion": self.key(obj),
                "confirm_url": self.confirm_url(obj),
                "next_url": next_url,
                "clear_next": self.clear_next(obj) or next_url,
                "other_link_label": self.other_link_label,
                "can_inspect": can_inspect,
                "can_clear": Cap.INSPECTION_OVERRIDE in caps,
                "can_confirm": self.can_confirm(caps),
            },
        }

    def warning_text(self, count: int) -> str:
        noun = self.noun if count == 1 else self.noun_plural
        verb = "needs" if count == 1 else "will need"
        return f"{count} {noun} today {verb} a {self.pregame_word} inspection."

    # --- the occasions of a team -----------------------------------------------------------

    def _upcoming_rows(self, team_ids):
        """The rows of any of ``team_ids`` that can still be played, soonest first."""
        return (
            self.queryset()
            .filter(self.team_q(team_ids), status__in=self.open_statuses)
            .select_related(*self.select)
            .order_by(F(self.start_field).asc(nulls_last=True), *self.order_tail)
        )

    def _built(self, rows) -> dict[int, Occasion]:
        """``{row pk: Occasion}``, the labels of all ``rows`` asked for in one go."""
        rows = list(rows)
        labels = self.labels(rows)
        out = {}
        for obj in rows:
            label = labels[obj.pk]
            start = self.start(obj)
            if start is not None:
                tz = tournament_tz(obj.stage.league.tournament)
                label += f" at {start.astimezone(tz):%H:%M %Z}"
            out[obj.pk] = Occasion(self.key(obj), start, label)
        return out

    def _occasions_of(self, first) -> dict[int, Occasion]:
        """``{team id: Occasion}`` for ``{team id: row}``."""
        built = self._built(first.values())
        return {team_id: built[obj.pk] for team_id, obj in first.items()}

    def _first_per_team(self, rows, team_ids) -> dict:
        """``{team id: first of rows}`` (in the order given) for the teams of ``team_ids``."""
        first: dict = {}
        for obj in rows:
            for team_id in self.team_ids(obj):
                if team_id in team_ids:
                    first.setdefault(team_id, obj)
        return first

    def next_occasions(self, teams, now: datetime.datetime | None = None) -> dict[int, Occasion]:
        """``{team id: its soonest occasion still to come}`` for ``teams``, in one query for
        the rows (and one for the labels, where a sport needs it). Teams with none are absent."""
        team_ids = {team.pk for team in teams}
        if not team_ids:
            return {}
        now = now or timezone.now()
        rows = (o for o in self._upcoming_rows(team_ids) if self.is_next(o, now))
        return self._occasions_of(self._first_per_team(rows, team_ids))

    def next_occasion(self, team, now: datetime.datetime | None = None) -> Occasion | None:
        """The team's soonest occasion still to come."""
        return self.next_occasions([team], now).get(team.pk)

    def _rows_on(self, team_ids, day: datetime.date, tournament):
        start, end = day_bounds(day, tournament_tz(tournament))
        rows = self.queryset().filter(
            self.team_q(team_ids),
            **{f"{self.start_field}__gte": start, f"{self.start_field}__lt": end},
        )
        if self.cancelled_status is not None:
            rows = rows.exclude(status=self.cancelled_status)
        return rows.select_related(*self.select).order_by(self.start_field, "pk")

    def first_occasions_on(self, teams, day: datetime.date) -> dict[int, Occasion]:
        """``{team id: its first occasion on the tournament-local day}`` for ``teams`` (all of
        one tournament), batched like ``next_occasions``."""
        teams = list(teams)
        if not teams:
            return {}
        team_ids = {team.pk for team in teams}
        rows = self._rows_on(team_ids, day, teams[0].league.tournament)
        return self._occasions_of(self._first_per_team(rows, team_ids))

    def occasions_on(self, teams, day: datetime.date) -> list[Occasion]:
        """The occasions any of ``teams`` (all of one tournament) take part in on the
        tournament-local ``day``, in time order."""
        teams = list(teams)
        if not teams:
            return []
        rows = list(self._rows_on({team.pk for team in teams}, day, teams[0].league.tournament))
        built = self._built(rows)
        return [built[obj.pk] for obj in rows]

    def occasion_teams(self, key: str) -> tuple[Occasion, list[int]] | None:
        """The occasion ``key`` and the ids of the teams it puts in front of the gate; None
        when it is gone."""
        obj = self.get(key)
        if obj is None:
            return None
        return self._built([obj])[obj.pk], list(self.team_ids(obj))

    def occasion_label(self, key: str) -> str:
        """The words for one occasion key ("match 14"); ``""`` when it is gone."""
        obj = self.get(key)
        return self.label(obj) if obj is not None else ""

    def occasion_heading(self, key: str, tournament) -> str:
        """``heading`` for one occasion key of ``tournament``; ``""`` when it is gone or is
        another tournament's, whose team names are not shown."""
        obj = self.get(key)
        if obj is None or obj.stage.league.tournament_id != tournament.pk:
            return ""
        return self.heading(obj)

    def occasion_error(self, robot, setup, key: str) -> str | None:
        """Why an inspection cannot be recorded for the occasion ``key`` (None when it can)."""
        obj = self.get(key)
        if obj is None:
            return f"That {self.noun} does not exist."
        return self.error(robot, setup, obj)

    def occasion_starts(self, keys) -> dict[str, datetime.datetime | None]:
        """When each occasion in ``keys`` starts (absent or None: unscheduled)."""
        pks = {pk: key for key in keys if (pk := self.pk(key)) is not None}
        if not pks:
            return {}
        return {
            pks[pk]: start
            for pk, start in self.model.objects.filter(pk__in=pks).values_list(
                "pk", self.start_field
            )
        }

    # --- audit and deletion ----------------------------------------------------------------

    def marker(self, obj) -> dict:
        """The audit marker naming the occasion an action happened for."""
        return {"context_match": {"id": obj.pk, "code": self.code(obj)}}

    def _takes_its_inspections(self, sender, instance, **kwargs):
        """A pre-game or pre-run inspection belongs to its row and goes with it (each
        inspection is audit logged)."""
        for inspection in Inspection.objects.filter(occasion=self.key(instance)):
            inspection.delete()

    def connect_signals(self) -> None:
        """Track deletions of the row for the audit entries and take its inspections with it."""
        from inspection.removal import track

        track(self.model, self.noun)
        pre_delete.connect(
            self._takes_its_inspections,
            sender=self.model,
            weak=False,
            dispatch_uid=f"inspection_{self.noun}_takes_its_inspections",
        )
