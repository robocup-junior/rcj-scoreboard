"""The tournament setup wizard (#310): a stepper over the same services the standalone pages use.

Every step saves immediately and is resumable (decided 2026-10-29); each is skippable and can be
revisited. A step only calls the services of the page that owns the thing it sets up (the league
picker's ``create_catalog_leagues``, the schedule settings, ...), so what it makes is edited
there afterwards. Steps are listed in ``STEPS``; each later wizard PR adds its route and entry.
"""

import zoneinfo
from dataclasses import dataclass

from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Count
from django.shortcuts import redirect
from django.views.generic import TemplateView
from django.views.generic.edit import FormView

from core import setup_templates
from core.archive_views import TournamentLockedPostMixin
from core.crud import FailedSaveStatusMixin
from core.event_block_setup import create_blocks, event_days, plan_blocks, venue_events
from core.field_setup import create_table_batch, fill_window_availability
from core.forms.setup_wizard import (
    DaysStepForm,
    LeaguesStepForm,
    PlansStepForm,
    VenueStepForm,
    existing_catalog_leagues,
)
from core.forms.tournament import set_league_overrides
from core.league_catalog import BY_KEY
from core.league_setup import create_catalog_leagues
from core.mixins import CapabilityRequiredMixin
from core.models import League, NotificationSettings, Stage, Team
from core.roles import Cap
from core.views.league import _in_use, _with_usage
from soccer.models import LeagueScheduleOverrides
from soccer.stage_plan import create_stage_plan, specs_from_template


@dataclass(frozen=True)
class Step:
    key: str  # the route is tournament:setup_<key>
    label: str
    hint: str


STEPS = (
    Step("leagues", "Leagues and defaults", "Pick the leagues and the soccer slot length."),
    Step("days", "Event days", "Playing hours, the opening ceremony, lunch and the awards."),
    Step("venue", "Venue", "Soccer tables in numbered batches, with their playing hours."),
    Step(
        "plans",
        "Stage plans",
        "How each soccer league is played, from the first stage to the final.",
    ),
    Step("people", "People", "Committee members, referees and teams."),
    Step("review", "Review", "What was set up, and on to the dashboard."),
)


def step_done(tournament, key: str) -> bool:
    """Whether a step has anything to show for it. The people and review steps write nothing,
    so they are never "done" by themselves; the to-do engine of #386 replaces this later."""
    if key == "leagues":
        return tournament.leagues.exists()
    if key == "days":
        return venue_events(tournament).exists() or tournament.time_window() is not None
    if key == "venue":
        return tournament.fields.exists()
    if key == "plans":
        soccer = tournament.leagues.filter(league_type="soccer")
        return soccer.exists() and not soccer.filter(stages__isnull=True).exists()
    return False


def next_open_step(tournament) -> Step | None:
    """The first step with nothing done yet, among the ones that write something."""
    return next(
        (
            s
            for s in STEPS
            if s.key not in ("people", "review") and not step_done(tournament, s.key)
        ),
        None,
    )


class _SetupMixin(CapabilityRequiredMixin):
    """Hosts only: the wizard changes tournament-wide settings."""

    required_caps = Cap.TOURNAMENT_SETTINGS

    @property
    def template(self):
        return setup_templates.load(self.tournament.setup_template)

    def step_url(self, key: str) -> str:
        return self.url(f"tournament:setup_{key}")

    def next_step_url(self, key: str) -> str:
        keys = [s.key for s in STEPS]
        i = keys.index(key) + 1
        return self.step_url(keys[i]) if i < len(keys) else self.url("tournament:setup")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["steps"] = [
            {"step": s, "url": self.step_url(s.key), "done": self.is_done(s.key)} for s in STEPS
        ]
        ctx["template"] = self.template
        return ctx

    def is_done(self, key: str) -> bool:
        return step_done(self.tournament, key)


class SetupOverviewView(_SetupMixin, TemplateView):
    """``setup/``: the steps with their state; where to resume."""

    template_name = "setup/overview.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        todo = next(
            (
                s
                for s in ctx["steps"]
                if not s["done"] and s["step"].key not in ("people", "review")
            ),
            None,
        )
        ctx["resume"] = todo
        return ctx


class SetupLeaguesView(TournamentLockedPostMixin, _SetupMixin, FailedSaveStatusMixin, FormView):
    """``setup/leagues/``: add catalog leagues and set the soccer slot and grid start for all."""

    template_name = "setup/leagues.html"
    form_class = LeaguesStepForm

    @property
    def _own_values(self) -> dict[int, str]:
        rows = LeagueScheduleOverrides.objects.filter(league__tournament=self.tournament)
        labels = {}
        for row in rows.select_related("league").order_by("league__order"):
            parts = []
            if row.match_duration is not None:
                parts.append(f"slot {int(row.match_duration.total_seconds() // 60)} min")
            if row.grid_anchor is not None:
                parts.append(f"grid start {row.grid_anchor:%H:%M}")
            if parts:
                labels[row.league_id] = f"{row.league.abbrev}: {', '.join(parts)}"
        return labels

    def get_form_kwargs(self):
        existing = existing_catalog_leagues(self.tournament.leagues.all())
        usage = {
            league.pk: _in_use(league) for league in _with_usage(self.tournament.leagues.all())
        }
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "template": self.template,
            "existing": existing,
            "locked": {key: usage[lg.pk] for key, lg in existing.items() if usage[lg.pk]},
            "own_values": self._own_values,
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["current"] = "leagues"
        return ctx

    def _posted(self) -> list[tuple[str, str]]:
        """The submitted fields, to repeat on the confirmation page."""
        skip = {"csrfmiddlewaretoken", "confirm_remove"}
        return [
            (name, value)
            for name, values in self.request.POST.lists()
            if name not in skip
            for value in values
        ]

    def _remove(self, leagues) -> tuple[list[str], list[str]]:
        """Delete the confirmed leagues that are still unused, re-counted under the lock.

        One league at a time, so each delete reaches the audit log. Returns the removed and the
        kept abbreviations.
        """
        removed, kept = [], []
        for league in leagues:
            fresh = _with_usage(League.objects.filter(pk=league.pk)).first()
            if fresh is None:
                continue
            if _in_use(fresh):
                kept.append(fresh.abbrev)
            else:
                fresh.delete()
                removed.append(fresh.abbrev)
        return removed, kept

    def form_valid(self, form):
        tournament = self.tournament
        existing = form.existing
        new = [BY_KEY[key] for key in form.cleaned_data["leagues"] if key not in existing]
        removals = [form.existing_leagues[key] for key in form.removals]
        if removals and not self.request.POST.get("confirm_remove"):
            return self.render_to_response(
                self.get_context_data(form=form, confirm_removal=removals, posted=self._posted())
            )
        taken = {league.abbrev for league in tournament.leagues.all()}
        clash = [entry.abbrev for entry in new if entry.abbrev in taken]
        if clash:
            form.add_error(
                "leagues",
                f"Can't add {', '.join(clash)}: a league with that code exists. "
                "Use the Choose leagues page to sort it out.",
            )
            return self.form_invalid(form)
        with transaction.atomic():
            removed, kept = self._remove(removals)
            created = create_catalog_leagues(tournament, new)
            schedule = tournament.schedule_template
            schedule.default_match_duration = form.slot
            schedule.grid_anchor = form.cleaned_data["grid_start"]
            schedule.save(update_fields=["default_match_duration", "grid_anchor"])
            for league in tournament.leagues.filter(pk__in=form.cleaned_data["use_shared"]):
                set_league_overrides(league, match_duration=None, grid_anchor=None)
        if removed:
            messages.success(self.request, f"Removed {', '.join(removed)}.")
        for abbrev in kept:
            messages.warning(self.request, f"Kept {abbrev}: it was used since the page loaded.")
        if created:
            messages.success(
                self.request, f"Added {', '.join(league.abbrev for league in created)}."
            )
        messages.success(self.request, "Saved the soccer defaults.")
        return redirect(self.next_step_url("leagues"))


class SetupDaysView(TournamentLockedPostMixin, _SetupMixin, FailedSaveStatusMixin, FormView):
    """``setup/days/``: the daily hours and the template's event blocks on each day."""

    template_name = "setup/days.html"
    form_class = DaysStepForm

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "planned": plan_blocks(self.tournament, self.template),
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["current"] = "days"
        tz = zoneinfo.ZoneInfo(self.tournament.timezone)
        by_day = {day: [] for day in event_days(self.tournament)}
        for block in venue_events(self.tournament):
            start, end = block.starts_at.astimezone(tz), block.ends_at.astimezone(tz)
            block.local_start, block.local_end = start.time(), end.time()
            by_day.setdefault(start.date(), []).append(block)
        ctx["days"] = [
            {
                "date": day,
                "number": number,
                "blocks": by_day[day],
                "planned": [
                    p for p in ctx["form"].planned.values() if p.date == day and not p.exists
                ],
            }
            for number, day in enumerate(by_day, start=1)
        ]
        return ctx

    def form_valid(self, form):
        tournament = self.tournament
        with transaction.atomic():
            start, end = form.cleaned_data["day_starts_at"], form.cleaned_data["day_ends_at"]
            if (start, end) != (tournament.day_starts_at, tournament.day_ends_at):
                tournament.day_starts_at, tournament.day_ends_at = start, end
                tournament.save(update_fields=["day_starts_at", "day_ends_at", "updated_at"])
            created = create_blocks(tournament, form.chosen_blocks())
        if created:
            messages.success(self.request, f"Added {len(created)} event block(s).")
        messages.success(self.request, "Saved the event days.")
        return redirect(self.next_step_url("days"))


class SetupVenueView(TournamentLockedPostMixin, _SetupMixin, FailedSaveStatusMixin, FormView):
    """``setup/venue/``: soccer tables in batches by table type, each for the leagues of its type.

    Rescue arenas and rounds, and the shared "Soccer playing times" profile of the fields plan,
    are not part of this step yet (they need the rescue field model decision and #377 C).
    """

    template_name = "setup/venue.html"
    form_class = VenueStepForm

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "template": self.template,
        }

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["current"] = "venue"
        ctx["tables"] = list(self.tournament.fields.prefetch_related("leagues"))
        return ctx

    def form_valid(self, form):
        tournament, data = self.tournament, form.cleaned_data
        made = []
        with transaction.atomic():
            for kind in ("2v2", "1v1"):
                count = data.get(f"tables_{kind}") or 0
                if count:
                    made += create_table_batch(
                        tournament,
                        count=count,
                        table_type=kind,
                        prefix=data["prefix"],
                        leagues=form.leagues_by_type[kind],
                    )
            windows = 0
            if made and data["fill_hours"]:
                windows = fill_window_availability(tournament, made, actor=self.request.user)
        if made:
            messages.success(
                self.request,
                f"Added {len(made)} table(s), {made[0].name} to {made[-1].name}."
                + (f" Gave them {windows} availability window(s)." if windows else ""),
            )
        return redirect(self.next_step_url("venue"))


class SetupPlansView(TournamentLockedPostMixin, _SetupMixin, FailedSaveStatusMixin, FormView):
    """``setup/plans/``: the template's stage plan for each soccer league that has no stages.

    "Swiss (auto rounds) → Finals (a top-4 bracket with a third-place match)" by default. A league that already has
    stages is left alone and shown with a link to its page. Only stages and their configs are
    made now; planned knockout slots come with ``soccer.stage_plan.create_stage_plan`` once #378's
    planned rounds are on this branch.
    """

    template_name = "setup/plans.html"
    form_class = PlansStepForm

    @property
    def _soccer_leagues(self):
        return list(
            self.tournament.leagues.filter(league_type="soccer")
            .annotate(stage_total=Count("stages"))
            .order_by("order", "name")
        )

    def get_form_kwargs(self):
        leagues = [league for league in self._soccer_leagues if not league.stage_total]
        return {**super().get_form_kwargs(), "tournament": self.tournament, "leagues": leagues}

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["current"] = "plans"
        ctx["planned_leagues"] = [lg for lg in self._soccer_leagues if lg.stage_total]
        ctx["plan"] = self.template.soccer.stage_plan if self.template else ()
        return ctx

    def form_valid(self, form):
        template = self.template
        if template is None or not template.soccer.stage_plan:
            form.add_error(None, "This tournament has no template to take a plan from.")
            return self.form_invalid(form)
        made = []
        try:
            with transaction.atomic():
                for league, rounds in form.chosen():
                    # Re-read under the lock: a stage made since the page loaded stops the plan.
                    if league.stages.exists():
                        continue
                    specs = specs_from_template(template.soccer.stage_plan, swiss_rounds=rounds)
                    create_stage_plan(league, specs)
                    made.append(league.abbrev)
        except ValidationError as exc:
            form.add_error(None, exc)
            return self.form_invalid(form)
        if made:
            messages.success(self.request, f"Planned the stages of {', '.join(made)}.")
        return redirect(self.next_step_url("plans"))


class SetupPeopleView(_SetupMixin, TemplateView):
    """``setup/people/``: where committee members, referees and teams are added (links and counts)."""

    template_name = "setup/people.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        t = self.tournament
        ctx["current"] = "people"
        ctx["counts"] = {
            "staff": t.staff_grants.values("user").distinct().count() + t.memberships.count(),
            "referees": t.referees.count(),
            "teams": Team.objects.filter(league__tournament=t).count(),
            "join_links": t.join_links.filter(active=True).count(),
        }
        return ctx


class SetupReviewView(_SetupMixin, TemplateView):
    """``setup/review/``: what was made, with a link to edit each, and Finish."""

    template_name = "setup/review.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        t = self.tournament
        ctx["current"] = "review"
        ctx["leagues"] = list(t.leagues.order_by("order", "name"))
        ctx["tables"] = list(t.fields.order_by("name"))
        ctx["teams"] = Team.objects.filter(league__tournament=t).count()
        ctx["referees"] = t.referees.count()
        ctx["blocks"] = venue_events(t).count()
        ctx["stages"] = Stage.objects.filter(league__tournament=t).count()
        ctx["open_step"] = next_open_step(t)
        ctx["notifications"] = NotificationSettings.for_tournament(t)
        return ctx
