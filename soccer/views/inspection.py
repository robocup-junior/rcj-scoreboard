"""Robot inspection: league profile, dashboard, per-robot recording, photos and modules."""

import datetime
import re
from functools import cached_property
from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.generic import FormView, TemplateView, View

from core import wizard
from core.archive import lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.crud import FormPageMixin
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin
from core.models import Team, tournament_tz
from core.nav import safe_next_url
from core.roles import Cap, Sport
from soccer.inspection import (
    MAC_PATTERN,
    clear_if_all_met,
    clear_open_conditional,
    day_bounds,
    first_match_starts,
    league_inspection_robots,
    mint_robots,
    normalize_mac,
    rollup_status,
    sync_conditions,
    tournament_today,
)
from soccer.inspection_checklists import checklist_for as checklist_for_league
from soccer.inspection_criteria import BATTERY, CHOICE, describe_battery, template_for
from soccer.inspection_custom import checklist_for, custom_items_for, switched_off_keys
from soccer.inspection_forms import (
    InspectionCustomItemForm,
    LeagueInspectionProfileForm,
    ModuleForm,
    RobotPhotoForm,
    build_inspection_form_class,
)
from soccer.inspection_photos import ROBOT_PHOTO_MAX_BYTES
from soccer.inspection_rules import pregame_matches_today, pregame_warning_text
from soccer.match_numbers import find_match
from soccer.models import (
    Inspection,
    InspectionCustomItem,
    InspectionMeasurement,
    LeagueInspectionProfile,
    Module,
    Robot,
    RobotPhoto,
)


def _requested_date(request, today):
    try:
        return datetime.date.fromisoformat(request.GET.get("date") or "")
    except ValueError:
        return today


def _form_error_text(form):
    return "; ".join(e for errors in form.errors.values() for e in errors)


class LeagueInspectionProfileView(
    CapabilityRequiredMixin, LeagueScopedMixin, FormPageMixin, FormView
):
    template_name = "soccer/inspection/profile_form.html"
    form_class = LeagueInspectionProfileForm
    required_caps = Cap.LEAGUE_CONFIGURE

    def get_form_title(self):
        return f"Inspection profile — {self.league.name}"

    def get_form_kwargs(self):
        kwargs = super().get_form_kwargs()
        if not LeagueInspectionProfile.category_choices_for_league_type(self.league.league_type):
            raise Http404("League is not inspectable.")
        kwargs["league"] = self.league
        kwargs["instance"] = LeagueInspectionProfile.objects.filter(league=self.league).first()
        return kwargs

    def post(self, request, *args, **kwargs):
        if "dismiss_offer" in request.POST:  # "Not now" on the one-time every-game offer
            profile = LeagueInspectionProfile.objects.filter(league=self.league).first()
            if profile is not None and not profile.every_game_offer_dismissed:
                profile.every_game_offer_dismissed = True
                profile.save(update_fields=["every_game_offer_dismissed"])
            return redirect(request.path)
        return super().post(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        saved = ctx["form"].instance
        # Profiles that predate every-game mode get a one-time, dismissible offer to switch.
        ctx["every_game_offer"] = (
            saved.pk is not None
            and not saved.every_game_offer_dismissed
            and saved.mode != LeagueInspectionProfile.Mode.EVERY_GAME
            and LeagueInspectionProfile.Mode.EVERY_GAME
            in [value for value, _label in ctx["form"].fields["mode"].choices]
        )
        already = saved.pk is not None and saved.mode == LeagueInspectionProfile.Mode.EVERY_GAME
        # Shown while "before every match" is selected and not yet saved (JS follows the radios).
        ctx["pregame_today"] = 0 if already else pregame_matches_today(self.league)
        ctx["pregame_warning"] = pregame_warning_text(ctx["pregame_today"])
        ctx["pregame_selected"] = ctx["form"]["mode"].value() == "every_game"
        return ctx

    def form_valid(self, form):
        form.instance.league = self.league
        was_every_game = (
            form.instance.pk is not None
            and LeagueInspectionProfile.objects.filter(
                pk=form.instance.pk, mode=LeagueInspectionProfile.Mode.EVERY_GAME
            ).exists()
        )
        form.instance.every_game_offer_dismissed = True  # saving the profile settles the offer
        form.save()
        messages.success(self.request, "Inspection profile saved.")
        if form.instance.mode == LeagueInspectionProfile.Mode.EVERY_GAME and not was_every_game:
            count = pregame_matches_today(self.league)
            if count:
                messages.warning(self.request, pregame_warning_text(count))
        self.has_surplus = Robot.objects.filter(
            team__league=self.league, number__gt=form.instance.robots_per_team
        ).exists()
        return super().form_valid(form)

    def get_success_url(self):
        if getattr(self, "has_surplus", False):
            messages.warning(
                self.request, "Some robots are now above the profile. You can remove them here."
            )
            return self.url("soccer:inspection_surplus_robots")
        # Opened from the wizard's Inspection step: go back to it.
        if wizard.on_step(self.request, self.tournament, "inspect"):
            return reverse("tournament:setup_inspection", kwargs={"slug": self.tournament.slug})
        return self.url("tournament:league_detail")


class InspectionItemsView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """The hosts' own checks and notices for this league's checklist: list, and add (POST)."""

    template_name = "soccer/inspection/items.html"
    required_caps = Cap.LEAGUE_CONFIGURE

    @cached_property
    def profile(self):
        profile = getattr(self.league, "inspection_profile", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return profile

    @property
    def can_scope_tournament(self):
        return self.holds(Cap.TOURNAMENT_SETTINGS)

    def _form(self, data=None):
        return InspectionCustomItemForm(
            data, profile=self.profile, can_scope_tournament=self.can_scope_tournament
        )

    def get_context_data(self, **kwargs):
        kwargs.setdefault("form", self._form())
        off = switched_off_keys(self.league)
        return super().get_context_data(
            profile=self.profile,
            items=custom_items_for(self.league, self.profile.category, include_inactive=True),
            standard_items=[
                {"crit": crit, "off": crit.key in off}
                for crit in template_for(self.profile.category)
            ],
            can_scope_tournament=self.can_scope_tournament,
            **kwargs,
        )

    def post(self, request, *args, **kwargs):
        form = self._form(request.POST)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(form=form), status=400)
        data = form.cleaned_data
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            last = (
                InspectionCustomItem.objects.filter(tournament=self.tournament)
                .order_by("-position")
                .values_list("position", flat=True)
                .first()
            )
            InspectionCustomItem.objects.create(
                tournament=self.tournament,
                league=None if data["scope"] == form.SCOPE_TOURNAMENT else self.league,
                category=form.category,
                kind=data["kind"],
                label=data["label"],
                position=0 if last is None else last + 1,
            )
        messages.success(request, "Checklist item added.")
        return redirect(self.url("soccer:inspection_items"))


class InspectionItemUpdateView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """POST: rename a host-added item, or switch it off and on. Items are never deleted."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            item = get_object_or_404(
                InspectionCustomItem.objects.select_for_update(),
                Q(league__isnull=True) | Q(league=self.league),
                pk=self.kwargs["pk"],
                tournament=self.tournament,
            )
            if item.league_id is None and not self.holds(Cap.TOURNAMENT_SETTINGS):
                raise PermissionDenied(
                    "Only organizers change an item that applies to every league."
                )
            action = request.POST.get("action")
            if action == "toggle":
                item.active = not item.active
                item.save(update_fields=["active"])
            elif action == "rename":
                label = " ".join(request.POST.get("label", "").split())[:200]
                if not label:
                    messages.error(request, "Enter the text of the item.")
                    return redirect(self.url("soccer:inspection_items"))
                item.label = label
                item.save(update_fields=["label"])
            else:
                return HttpResponseBadRequest("Unknown action.")
        messages.success(request, "Checklist item updated.")
        return redirect(self.url("soccer:inspection_items"))


class InspectionStandardItemView(InspectionItemsView):
    """POST: switch a standard (rulebook) item off for this league, or back on.

    Switching off asks first: the first POST renders a confirmation naming the item, and only
    one carrying ``confirm`` switches it off. Both directions are audited saves.
    """

    template_name = "soccer/inspection/confirm_switch_off.html"
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        if not request.POST.get("key"):
            return HttpResponseBadRequest("Missing item.")
        crit = next(
            (c for c in template_for(self.profile.category) if c.key == request.POST.get("key")),
            None,
        )
        if crit is None:
            raise Http404("No such standard item in this league's checklist.")
        action = request.POST.get("action")
        if action == "off" and not request.POST.get("confirm"):
            return render(request, self.template_name, self.get_context_data(crit=crit))
        if action not in ("off", "on"):
            return HttpResponseBadRequest("Unknown action.")
        with transaction.atomic():
            lock_tournament(self.tournament.pk)
            # Lock the profile row, then save the whole list so the audit log shows the change.
            profile = LeagueInspectionProfile.objects.select_for_update().get(pk=self.profile.pk)
            keys = [k for k in (profile.switched_off_keys or []) if k != crit.key]
            if action == "off":
                keys.append(crit.key)
            profile.switched_off_keys = keys
            profile.save(update_fields=["switched_off_keys"])
        if action == "off":
            messages.warning(
                request,
                f"'{crit.label}' is switched off for {self.league.name}: it is not checked.",
            )
        else:
            messages.success(request, f"'{crit.label}' is checked again.")
        return redirect(self.url("soccer:inspection_items"))


class _NextMatches:
    """The dashboard's every-game "Next match" column."""

    def _next_matches(self, teams, view_date, tz) -> dict:
        """``{team_id: {"match", "clearance"}}``: each team's first unreported game that day."""
        from django.db.models import Q

        from soccer.inspection_rules import match_clearances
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
        profile = getattr(self.league, "inspection_profile", None)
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
        profile = getattr(self.league, "inspection_profile", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return Robot.objects.filter(
            team__league=self.league, number__gt=profile.robots_per_team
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
            robots=robots, profile=self.league.inspection_profile, **kwargs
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


class InspectionScanRobotView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """Resolve a scanned module MAC to the league's robot page, or bounce to the dashboard."""

    required_caps = Cap.SOCCER_INSPECT

    def get(self, request, *args, **kwargs):
        found = self._find_robot(request.GET.get("mac_address", ""))
        if isinstance(found, str):
            messages.error(request, found)
            return redirect(self.url("soccer:inspection_dashboard"))
        return redirect(
            self.url("soccer:robot_inspection", team_pk=found.team.pk, number=found.number)
        )

    def _find_robot(self, raw):
        """The robot for ``raw``, or the user-facing error string."""
        mac = normalize_mac(raw)
        if not re.fullmatch(MAC_PATTERN, mac):
            return "Scanned QR code is not a valid module MAC address."
        profile = getattr(self.league, "inspection_profile", None)
        if profile is None:
            return "League is not inspectable."
        module = (
            Module.objects.select_related("robot__team__league")
            .filter(tournament=self.tournament, mac_address__iexact=mac)
            .first()
        )
        if module is None:
            return f"No registered module with MAC {mac}."
        robot = module.robot
        if robot is None:
            return f"Module {mac} is registered but not assigned to a robot."
        if robot.team.league_id != self.league.id:
            return (
                f"Module {mac} belongs to {robot.team.league.abbrev}/{robot.team.name}, "
                "not this league."
            )
        if robot.number > profile.robots_per_team:
            return f"Module {mac} belongs to a robot outside this league's inspection profile."
        return robot


def _existing_robot_numbers(teams) -> set:
    """``{(team_id, number)}`` of the Robot rows that exist for ``teams``."""
    return set(Robot.objects.filter(team__in=teams).values_list("team_id", "number"))


class _RobotScopedMixin(CapabilityRequiredMixin, LeagueScopedMixin):
    """Resolve the URL's robot within this league's profile; anything foreign 404s."""

    required_caps = Cap.SOCCER_INSPECT

    @cached_property
    def profile(self):
        profile = getattr(self.league, "inspection_profile", None)
        if profile is None:
            raise Http404("League is not inspectable.")
        return profile

    @cached_property
    def robot(self):
        # Mint only numbers the profile fields: a stray row would count as uninspected forever.
        number = self.kwargs["number"]
        if not 1 <= number <= self.profile.robots_per_team:
            raise Http404("No such robot in this league's inspection profile.")
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        if self.tournament.is_archived:  # read-only: a GET must not insert rows either
            return get_object_or_404(Robot, team=team, number=number)
        robot, _ = Robot.objects.get_or_create(team=team, number=number)
        return robot

    def redirect_to_robot(self, saved=None, anchor=None, date=None, match=None):
        """Back to the robot page; ``saved`` flashes that section, ``anchor`` scrolls to it.

        ``date`` (a past day the committee corrected) keeps that day on screen.
        """
        kwargs = {"team_pk": self.kwargs["team_pk"], "number": self.kwargs["number"]}
        url = self.url("soccer:robot_inspection", **kwargs)
        query = {
            key: value
            for key, value in (("saved", saved), ("date", date), ("match", match))
            if value
        }
        if query:
            url += "?" + urlencode(query)
        if anchor:
            url += f"#{anchor}"
        return redirect(url)

    def can_edit_day(self, day, today) -> bool:
        """Today is for every inspector; a past day inside the event is the committee's."""
        if day == today:
            return True
        tournament = self.tournament
        return self.holds(Cap.SOCCER_INSPECTION_OVERRIDE) and tournament.start_date <= day <= min(
            today, tournament.end_date
        )

    def posted_day(self, today):
        """The day a POST is about: its ``date`` field (default today); 403 when not editable."""
        try:
            day = datetime.date.fromisoformat(self.request.POST.get("date") or "")
        except ValueError:
            day = today
        if not self.can_edit_day(day, today):
            raise PermissionDenied("Only the soccer committee can change a past day.")
        return day

    def requested_match(self, code):
        """The match a pre-game inspection is for: ``(match, error)``; ``(None, None)`` without one."""
        from soccer.inspection_rules import pregame_match_error

        if not code:
            return None, None
        match = find_match(self.tournament, code)
        if match is None or match.number is None:
            return None, f"No match {code} in this tournament."
        correcting = (
            self.holds(Cap.SOCCER_INSPECTION_OVERRIDE)
            and self.robot.inspections.filter(for_match=match).exists()
        )
        error = pregame_match_error(self.robot, self.profile, match, correcting=correcting)
        return (None, error) if error else (match, None)

    def day_inspection(self, day, match=None):
        """The robot's record for ``day`` (the plain one), or the one for ``match``."""
        records = self.robot.inspections.all()
        if match is not None:
            return records.filter(for_match=match).first()
        return records.filter(inspection_date=day, for_match__isnull=True).first()

    def day_entries(self, day):
        """Every inspection of the robot on ``day``, labelled: the plain one, then per match."""
        records = list(
            self.robot.inspections.filter(inspection_date=day)
            .select_related(
                "for_match__home_team", "for_match__away_team", "checklist_version__checklist"
            )
            .order_by("for_match__scheduled_start", "pk")
        )
        every_game = self.profile.mode == self.profile.Mode.EVERY_GAME
        entries = []
        for record in records:
            match = record.for_match
            if match is not None:
                label = f"Before match {match.code}"
                teams = " vs ".join(t.name for t in (match.home_team, match.away_team) if t)
                label += f" ({teams})" if teams else ""
            else:
                label = "Extra inspection" if every_game else "Daily inspection"
            entries.append({"inspection": record, "label": label, "match": match})
        entries.sort(key=lambda e: e["match"] is not None)
        return entries

    def open_conditional(self):
        """The robot's clearance when its latest inspection is an open Conditional (any day)."""
        from soccer.inspection_rules import Need, day_clearances

        clearance = day_clearances(
            [self.robot.team], self.profile, tournament_today(self.tournament)
        )[self.robot.team_id]
        robot = clearance.robots[self.robot.number - 1]
        return robot if Need.CONDITIONS in robot.needs else None

    def robot_context(self, **kwargs):
        numbers = range(1, self.profile.robots_per_team + 1)
        if self.tournament.is_archived:  # only rows that exist; the rest would 404
            existing = _existing_robot_numbers([self.robot.team])
            numbers = [n for n in numbers if (self.robot.team_id, n) in existing]
        others = [n for n in numbers if n != self.robot.number]
        return self.get_context_data(
            robot=self.robot,
            team=self.robot.team,
            other_robots=others,
            open_block=self.open_conditional(),
            can_clear_conditions=self.holds(Cap.SOCCER_INSPECTION_OVERRIDE),
            **kwargs,
        )


def photo_context(robot, day):
    """The photos taken on ``day``: one per Top/Front/Bottom slot, plus numbered Others."""
    photos = list(robot.photos.filter(photo_date=day).order_by("created_at", "pk"))
    slots = {slot: None for slot in RobotPhoto.STANDARD_SLOTS}
    others = []
    for photo in photos:
        if photo.slot in slots:
            slots[photo.slot] = photo
        else:
            others.append(photo)
    labels = dict(RobotPhoto.SLOT_CHOICES)
    return {
        "photo_slots": [(slot, labels[slot], photo) for slot, photo in slots.items()],
        "other_photos": others,
        "photo_max_bytes": ROBOT_PHOTO_MAX_BYTES,
        "photo_max_mb": ROBOT_PHOTO_MAX_BYTES // (1024 * 1024),
    }


class RobotInspectionView(TournamentLockedPostMixin, _RobotScopedMixin, TemplateView):
    """Record today's inspection for one robot; ``?date=`` shows another day read-only."""

    template_name = "soccer/inspection/robot.html"

    def get(self, request, *args, **kwargs):
        today = tournament_today(self.tournament)
        view_date = _requested_date(request, today)
        if not self.can_edit_day(view_date, today):
            return self._render_readonly(view_date, today)
        form_class = build_inspection_form_class(
            self.profile.category, self.league, checklist_for_league(self.league)
        )
        match, error = self.requested_match(request.GET.get("match"))
        if error:
            messages.error(request, error)
        return self._render(
            form_class(initial=self._initial_for(view_date, match)), day=view_date, match=match
        )

    def locked_post(self, request, *args, **kwargs):
        checklist = checklist_for_league(self.league)
        form = build_inspection_form_class(self.profile.category, self.league, checklist)(
            request.POST
        )
        today = tournament_today(self.tournament)
        day = self.posted_day(today)
        match, error = self.requested_match(request.POST.get("match"))
        if error:
            form.add_error(None, error)
        if error or not form.is_valid():
            return self._render(form, status=400, day=day, match=match)
        result = form.cleaned_data["result"]
        conditional = result == Inspection.Result.CONDITIONAL
        with transaction.atomic():
            previous = self.day_inspection(day, match)
            was_cleared = (
                previous is not None
                and previous.result == Inspection.Result.CONDITIONAL
                and previous.cleared_at is not None
            )
            defaults = {
                "result": result,
                "notes": form.cleaned_data.get("notes", ""),
                "inspected_by": request.user,
            }
            if checklist is not None:  # what was asked stays as it was, whatever is edited later
                defaults["checklist_version"] = checklist.current_version()
            if not conditional:  # only a Conditional can be cleared
                defaults.update(cleared_at=None, cleared_by=None, cleared_how="", clear_note="")
            if match is not None:  # one full inspection per robot and match
                inspection, _ = Inspection.objects.update_or_create(
                    robot=self.robot,
                    for_match=match,
                    defaults={**defaults, "inspection_date": day},
                )
            else:
                inspection, _ = Inspection.objects.update_or_create(
                    robot=self.robot, inspection_date=day, for_match=None, defaults=defaults
                )
            for crit, values, passed, inputs in form.measurement_rows():
                InspectionMeasurement.objects.update_or_create(
                    inspection=inspection,
                    criterion_key=crit.key,
                    defaults={**values, "passed": passed, "inputs": inputs},
                )
            if conditional:
                added = sync_conditions(inspection, form.condition_lines())
                if was_cleared and added:  # a new condition reopens a cleared Conditional
                    inspection.cleared_at, inspection.cleared_by = None, None
                    inspection.cleared_how, inspection.clear_note = "", ""
                    inspection.save(
                        update_fields=["cleared_at", "cleared_by", "cleared_how", "clear_note"]
                    )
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
            date=day.isoformat() if day != today else None,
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

    def _initial_for(self, today, match=None):
        inspection = self.day_inspection(today, match)
        if inspection is None:
            return {}
        initial = {
            "result": inspection.result,
            "notes": inspection.notes,
            "conditions": "\n".join(c.text for c in inspection.conditions.all()),
        }
        for m in inspection.measurements.all():
            value = m.value_choice or (
                m.value_number if m.value_number is not None else m.value_bool
            )
            if value is None:
                continue
            key = f"crit_{m.criterion_key}"
            mode = m.inputs.get("mode")
            if mode == "cells":
                initial[f"{key}_cell_type"] = m.inputs["cell_type"]
                initial[f"{key}_cells"] = m.inputs["cells"]
            elif mode == "measured":
                initial[f"{key}_measured"] = value
                initial[f"{key}_cell_type"] = m.inputs.get("cell_type", "")
                initial[f"{key}_tolerance"] = m.inputs.get("tolerance_pct")
            else:
                initial[key] = value
        return initial

    def _render(self, form, status=200, day=None, match=None):
        from soccer.inspection_rules import upcoming_matches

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
        measurements = {m.criterion_key: m for m in inspection.measurements.all()}
        # An item switched off since still shows its recorded answer.
        criteria = (*criteria, *(c for c in off if c.key in measurements))
        return [
            {
                "crit": crit,
                "measurement": measurements.get(crit.key),
                "choice_label": dict(crit.choices).get(measurements[crit.key].value_choice, "")
                if crit.kind == CHOICE and crit.key in measurements
                else "",
                "how": describe_battery(
                    measurements[crit.key].inputs, measurements[crit.key].value_number
                )
                if crit.kind == BATTERY and crit.key in measurements
                else "",
            }
            for crit in criteria
        ]

    def _render_readonly(self, view_date, today):
        entries = self.day_entries(view_date)
        recorded = {
            m.criterion_key for entry in entries for m in entry["inspection"].measurements.all()
        }
        criteria, notices, off = checklist_for(
            self.league, self.profile.category, recorded_keys=recorded, with_switched_off=True
        )
        for entry in entries:
            version = entry["inspection"].checklist_version
            if version is None:  # recorded before checklists were pinned: today's reading
                entry["crit_rows"] = self._crit_rows(entry["inspection"], criteria, off)
                entry["notices"] = notices
                entry["switched_off"] = [c for c in off if c.key not in recorded]
                continue
            # Recorded against a checklist: its labels as they were, never today's.
            entry["version"] = version
            entry["crit_rows"] = self._crit_rows(entry["inspection"], version.criteria(), ())
            entry["notices"] = [
                row for row in version.items if row["kind"] == "notice" and row["active"]
            ]
            entry["switched_off"] = []
        context = self.robot_context(
            entries=entries,
            **self.photo_context(view_date),
            view_date=view_date,
            date_query=f"?date={view_date.isoformat()}",
            is_past=view_date < today,
        )
        return render(self.request, "soccer/inspection/robot_readonly.html", context)


class RobotInspectionClearView(TournamentLockedPostMixin, _RobotScopedMixin, View):
    """The soccer committee clears a robot's open Conditional; the note says why."""

    required_caps = Cap.SOCCER_INSPECTION_OVERRIDE

    def locked_post(self, request, *args, **kwargs):
        note = (request.POST.get("clear_note") or "").strip()[:500]
        block = self.open_conditional()
        if block is None:
            messages.info(request, f"Robot {self.robot.number} has no open conditions.")
        elif not note:
            messages.error(request, "Write a note saying why the conditions are cleared.")
        else:
            clear_open_conditional(block.inspection, user=request.user, note=note)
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


class RobotInspectionDeleteView(TournamentLockedPostMixin, _RobotScopedMixin, View):
    """The committee deletes a day's inspection (the day is in the body, never in the URL)."""

    required_caps = Cap.SOCCER_INSPECTION_OVERRIDE

    def locked_post(self, request, *args, **kwargs):
        today = tournament_today(self.tournament)
        day = self.posted_day(today)
        raw = (request.POST.get("inspection") or "").strip()
        if re.fullmatch("[0-9]+", raw):  # one of the day's records, e.g. a pre-game one
            inspection = self.robot.inspections.filter(pk=int(raw), inspection_date=day).first()
        else:
            inspection = self.day_inspection(day)
        if inspection is None:
            messages.info(request, f"No inspection of robot {self.robot.number} on {day}.")
        else:
            what = (
                f"pre-game inspection for match {inspection.for_match.code}"
                if inspection.for_match_id
                else "inspection"
            )
            inspection.delete()  # measurements and conditions cascade; photos keep their files
            messages.success(request, f"Deleted the {day} {what} of robot {self.robot.number}.")
        return self.redirect_to_robot()


class RobotPhotoUploadView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        form = RobotPhotoForm(request.POST, request.FILES)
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
                if photo.slot in RobotPhoto.STANDARD_SLOTS:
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


class RobotPhotoServeView(_RobotScopedMixin, View):
    """Stream a photo behind the inspection gate; MEDIA_URL is not served in production.

    ``?variant=thumb`` serves the thumbnail (the original when there is none yet).
    """

    def get(self, request, *args, **kwargs):
        photo = get_object_or_404(RobotPhoto, pk=self.kwargs["photo_pk"], robot=self.robot)
        field = (
            photo.thumbnail
            if request.GET.get("variant") == "thumb" and photo.thumbnail
            else photo.image
        )
        try:
            return FileResponse(field.open("rb"))
        except FileNotFoundError as exc:
            raise Http404("Photo file is missing from storage.") from exc


class RobotPhotoDeleteView(_RobotScopedMixin, View):
    def post(self, request, *args, **kwargs):
        photo = get_object_or_404(RobotPhoto, pk=self.kwargs["photo_pk"], robot=self.robot)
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
    """The registry: inspectors read it, the committee registers and edits."""

    template_name = "soccer/inspection/modules.html"
    required_caps = {"GET": Cap.SOCCER_INSPECT, "POST": Cap.SOCCER_MODULES_MANAGE}

    def get_context_data(self, **kwargs):
        modules = Module.objects.filter(tournament=self.tournament).select_related(
            "robot__team", "team"
        )
        return super().get_context_data(modules=modules, **kwargs)


class ModuleEditView(FormPageMixin, _ModuleFormView):
    """Edit a module's MAC / type / label; ``?next=`` (validated) returns to the opener."""

    template_name = "soccer/inspection/module_edit.html"
    submit_label = "Save changes"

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
