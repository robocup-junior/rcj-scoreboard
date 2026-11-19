"""League standings: a leaf URL redirecting to the current stage, and the per-stage table."""

from django.db.models import Count, Max, Q
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.mixins import LeagueScopedMixin, PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin
from core.models import League, Stage
from core.roles import Cap
from core.saved_filters import FilterState, count_label, leagues_cleaner
from soccer import place_overrides, run_state
from soccer.models import Match
from soccer.overall_results import final_ranking_context
from soccer.scoring import counted_note_context


def _selectable_stages(league, current_stage=None):
    """Stages with a non-bye match (standings are public, never gated by publication); the
    page's own stage is always kept."""
    stages = list(
        Stage.objects.filter(league=league)
        .annotate(nonbye_match_count=Count("matches", filter=Q(matches__is_bye=False)))
        .exclude(nonbye_match_count=0)
        .order_by("order")
    )
    if current_stage is not None and current_stage not in stages:
        stages = sorted([*stages, current_stage], key=lambda s: s.order)
    return stages


def _standings_context(league, stage, caps=frozenset()):
    """Page context; ``stage`` is ``None`` on the empty state of a league with no stages yet."""
    context = {
        "stage": stage,
        "run_state": None,
        "has_results": False,
        "is_final_table": False,
        "stages_for_selector": _selectable_stages(league, stage),
        "last_updated_at": None,
        "final_ready": False,
        "overall_rows": [],
        "ranking": None,
        "can_override": False,
        "override_url": "",
        "qualify_url": "",
        "qual_ids": (),
        "unpublished_ranking_change": False,
    }
    context.update(final_ranking_context(league, caps))
    context.update(
        counted_note_context(
            league.goal_diff_cap if league.league_type == "soccer" else None, league
        )
    )
    if stage is not None:
        state = run_state.get_stage_run_state(stage)
        context["run_state"] = state
        context["has_results"] = any(state.by_status.get(s) for s in Match.REPORTED_STATUSES)
        matches = Match.objects.filter(stage=stage)
        context["last_updated_at"] = matches.aggregate(m=Max("updated_at"))["m"]
        # The league's last stage with every match closed: its table is the final ranking (W-32).
        last = Stage.objects.filter(league=league).order_by("-order").first()
        context["final_ready"] = bool(
            last is not None
            and last.pk == stage.pk
            and state.total
            and not state.blocking_count
            and context["has_results"]
        )
        # The wording "Final ranking" is the declaration: published by hand (D-V4-14); the
        # table itself stays public as the live standings.
        context["is_final_table"] = context["final_ready"] and context["final_visible"]
        # Organizer overrides of the shown places (computed outcomes stay as they are).
        shown = place_overrides.shown_for(stage, caps)
        context["overall_rows"] = place_overrides.apply_to_standings(state.standings_overall, shown)
        context["overall_rows"], context["qual_ids"] = place_overrides.apply_qualification(
            context["overall_rows"], state.cut, caps, stage
        )
        context["qualify_url"] = (
            reverse(
                "soccer:qualify_override",
                kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
            )
            if state.cut is not None
            else ""
        )
        if state.final_ranking is not None:
            context["ranking"] = place_overrides.apply_to_ranking(state.final_ranking, shown)
        context["can_override"] = Cap.SCHEDULE_EDIT in caps and not league.tournament.is_archived
        context["override_url"] = reverse(
            "soccer:place_override",
            kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk},
        )
        context["unpublished_ranking_change"] = Cap.SCHEDULE_EDIT in caps and (
            place_overrides.unpublished_change(
                league, stage.pk if place_overrides.is_final_stage(stage) else None
            )
        )
    return context


class _LeagueSwitchMixin:
    """The filter bar's league pick list: ticking another soccer league opens its standings."""

    def get(self, request, *args, **kwargs):
        picked = leagues_cleaner(self.tournament, within=self._soccer_leagues().values("pk"))(
            ",".join(request.GET.getlist("league"))
        )
        other = next((lg for lg in picked or () if lg.pk != self.league.pk), None)
        if other is not None:
            return redirect(
                "soccer:league_standings", slug=self.tournament.slug, abbrev=other.abbrev
            )
        return super().get(request, *args, **kwargs)

    def _soccer_leagues(self):
        return League.objects.filter(
            tournament=self.tournament, league_type=League.Type.SOCCER
        ).order_by("order", "abbrev")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        rows = ctx.get("overall_rows") or ()
        ctx["standings_leagues"] = list(self._soccer_leagues())
        ctx["standings_selected"] = [self.league.pk]
        ctx["state"] = FilterState()
        ctx["count_label"] = count_label(len(rows), len(rows), "team", filtered=False)
        return ctx


class LeagueStandingsRedirectView(
    _LeagueSwitchMixin, PublicOrMemberMixin, LeagueScopedMixin, TemplateView
):
    """Redirect to the league's current stage, or render the empty state when it has none."""

    template_name = "soccer/standings/host.html"

    def get(self, request, *args, **kwargs):
        stage = run_state.current_stage_for_league(self.league)
        if stage is not None:
            return redirect(self.url("soccer:stage_standings", pk=stage.pk))
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            **_standings_context(self.league, None, self.staff.caps(self.league)), **kwargs
        )


class StageStandingsView(
    _LeagueSwitchMixin, PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin, TemplateView
):
    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            **_standings_context(self.league, self.stage, self.staff.caps(self.league)), **kwargs
        )
