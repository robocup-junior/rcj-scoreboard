"""Standings: the full page (one card per league, soccer and rescue, chosen with the League
filter) and a soccer stage's own table."""

from django.db.models import Exists, Max, OuterRef
from django.urls import reverse
from django.views.generic import TemplateView

from core.mixins import LeagueScopedMixin, PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin
from core.models import League, Stage
from core.picklists import league_filter_groups
from core.roles import Cap
from core.saved_filters import FilterSpec, count_label, filter_chips, resolve_filters
from core.ui import tab_list
from soccer import place_overrides, run_state
from soccer.models import Match
from soccer.overall_results import final_ranking_context, final_ranking_published
from soccer.published import only_what_the_caller_may_see
from soccer.scoring import counted_note_context

#: ``core.saved_filters`` key of the full standings page (one filter for both sports).
STANDINGS_LIST = "standings"


def shown_stages(staff, league) -> list:
    """The league's stages with results ``staff`` may see, in order: a soccer stage with a
    reported match the caller may see (published, or any for schedule editors), a rescue stage
    whose ranking the caller may see (disclosed, or any for the committee)."""
    if league.league_type == League.Type.RESCUE:
        from rescue.views import ranking_stages

        return ranking_stages(staff, league)
    reported = only_what_the_caller_may_see(
        Match.objects.filter(
            stage=OuterRef("pk"), is_bye=False, status__in=Match.REPORTED_STATUSES
        ),
        staff,
        [league],
    )
    return list(Stage.objects.filter(league=league).filter(Exists(reported)).order_by("order"))


def stage_tabs(league, stages, active) -> list:
    """``{% page_tabs %}`` items when the league has more than one stage to show: each opens
    that stage's own table (soccer standings, rescue ranking)."""
    if len(stages) < 2:
        return []
    if league.league_type == League.Type.RESCUE:
        name = "rescue:stage_ranking"
    else:
        name = "soccer:stage_standings"
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev}
    return tab_list(
        active.pk if active else None,
        [(s.pk, s.name, reverse(name, kwargs={**kwargs, "pk": s.pk})) for s in stages],
    )


def _default_stage(league, stages):
    """The current stage when it has results to show, else the last stage that has."""
    current = run_state.current_stage_for_league(league)
    return current if current in stages else (stages[-1] if stages else None)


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


def _soccer_card(league, stage, stages, caps) -> dict:
    return {
        "league": league,
        "caps": caps,
        "tabs": stage_tabs(league, stages, stage),
        **_standings_context(league, stage, caps),
    }


def _rescue_card(staff, league, stages) -> dict:
    from rescue.views import _ranking_context

    _config, ctx = _ranking_context(staff, league.tournament, stages[-1])
    return {**ctx, "tabs": stage_tabs(league, stages, stages[-1])}


class LeagueStandingsView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    """Every league with something published for the caller, one card each, narrowed by the
    League filter (``?league=SIR&league=RL``; a league page links ``?league=<abbrev>``). The
    league in the address only scopes the URL."""

    template_name = "soccer/standings/full.html"

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        offered = []  # (league, its stages with results the caller may see)
        for league in tournament.leagues.filter(
            league_type__in=(League.Type.SOCCER, League.Type.RESCUE)
        ).order_by("order", "abbrev"):
            stages = shown_stages(self.staff, league)
            if stages or (
                league.league_type == League.Type.SOCCER and final_ranking_published(league)
            ):
                offered.append((league, stages))
        leagues = [lg for lg, _ in offered]
        abbrevs = [lg.abbrev for lg in leagues]

        def among(raw):
            given = set(raw.split(","))
            return [a for a in abbrevs if a in given] or None

        spec = FilterSpec(key=STANDINGS_LIST, fields={"league": among}, multi=frozenset({"league"}))
        state = resolve_filters(self.request, tournament, spec)
        chosen = state.values.get("league") or []
        cards = []
        for league, stages in offered:
            if chosen and league.abbrev not in chosen:
                continue
            if league.league_type == League.Type.RESCUE:
                cards.append(_rescue_card(self.staff, league, stages))
            else:
                stage = _default_stage(league, stages)
                cards.append(_soccer_card(league, stage, stages, self.staff.caps(league)))
        active = (
            {"league": ("League", [(a, a) for a in chosen], ",".join(chosen))} if chosen else {}
        )
        return super().get_context_data(
            cards=cards,
            league_groups=league_filter_groups(leagues, key="abbrev"),
            selected_leagues=chosen,
            state=state,
            chips=filter_chips(spec, active, carry=state.carry),
            count_label=count_label(len(cards), len(leagues), "league", filtered=bool(chosen)),
            **kwargs,
        )


class StageStandingsView(PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin, TemplateView):
    """One soccer stage's table, with tabs to the league's other stages."""

    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        stages = shown_stages(self.staff, self.league)
        card = _soccer_card(self.league, self.stage, stages, self.staff.caps(self.league))
        return super().get_context_data(card=card, **kwargs)
