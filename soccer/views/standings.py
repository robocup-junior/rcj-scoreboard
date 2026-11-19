"""League standings: a leaf URL redirecting to the current stage, and the per-stage table."""

from django.db.models import Count, Max, Q
from django.shortcuts import redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.ids import parse_pk
from core.mixins import LeagueScopedMixin, PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin
from core.models import League, Stage
from core.roles import Cap
from core.saved_filters import FilterState, count_label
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


def switch_redirect(request, league, stage, stages, stage_view):
    """The standings filter bar (League + Stage selects, shared with rescue's ranking page):
    another league opens that league's standings; another of ``stages`` opens its table."""
    tournament = league.tournament
    abbrev = request.GET.get("league")
    if abbrev and abbrev != league.abbrev and tournament.leagues.filter(abbrev=abbrev).exists():
        return redirect("soccer:league_standings", slug=tournament.slug, abbrev=abbrev)
    pk = parse_pk(request.GET.get("stage"))
    if pk is not None and (stage is None or pk != stage.pk) and any(s.pk == pk for s in stages):
        return redirect(stage_view, slug=tournament.slug, abbrev=league.abbrev, pk=pk)
    return None


def switch_context(league, stages, rows) -> dict:
    """Context of ``_league_filter.html``: every league of the tournament, rescue too."""
    return {
        "standings_leagues": list(league.tournament.leagues.order_by("order", "abbrev")),
        "standings_stages": stages,
        "state": FilterState(),
        "count_label": count_label(len(rows), len(rows), "team", filtered=False),
    }


class _StandingsPageMixin:
    template_name = "soccer/standings/host.html"

    def page_stage(self):
        return None

    def get(self, request, *args, **kwargs):
        stage = self.page_stage()
        self.stages = _selectable_stages(self.league, stage)
        switched = switch_redirect(
            request, self.league, stage, self.stages, "soccer:stage_standings"
        )
        return switched or super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(
            **_standings_context(self.league, self.page_stage(), self.staff.caps(self.league)),
            **kwargs,
        )
        ctx.update(switch_context(self.league, self.stages, ctx["overall_rows"]))
        return ctx


class LeagueStandingsRedirectView(
    _StandingsPageMixin, PublicOrMemberMixin, LeagueScopedMixin, TemplateView
):
    """Redirect to the league's current stage (a rescue league: its last ranking the caller may
    see), or render the empty state when there is none."""

    def get(self, request, *args, **kwargs):
        switched = switch_redirect(request, self.league, None, (), "")
        if switched is not None:
            return switched
        if self.league.league_type == League.Type.RESCUE:
            from rescue.views import ranking_stages

            stages = ranking_stages(self.staff, self.league)
            if stages:
                return redirect(self.url("rescue:stage_ranking", pk=stages[-1].pk))
            self.stages = []
            return TemplateView.get(self, request, *args, **kwargs)
        stage = run_state.current_stage_for_league(self.league)
        if stage is not None:
            return redirect(self.url("soccer:stage_standings", pk=stage.pk))
        return super().get(request, *args, **kwargs)


class StageStandingsView(
    _StandingsPageMixin, PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin, TemplateView
):
    def page_stage(self):
        return self.stage
