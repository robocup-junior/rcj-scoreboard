"""Standings: a league's full page (one card per stage with results, soccer and rescue) and a
soccer stage's own table."""

from django.db.models import Exists, Max, OuterRef
from django.urls import reverse
from django.views.generic import TemplateView

from core.mixins import LeagueScopedMixin, PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin
from core.models import League, Stage
from core.roles import Cap
from soccer import place_overrides, run_state
from soccer.models import Match
from soccer.overall_results import final_ranking_context
from soccer.published import only_what_the_caller_may_see
from soccer.scoring import counted_note_context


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


def _soccer_card(league, stage, caps) -> dict:
    return {"league": league, "caps": caps, **_standings_context(league, stage, caps)}


class LeagueStandingsView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    """The league's standings of every stage with results the caller may see, one card per
    stage in stage order; a soccer league's final ranking (the last stage's table, once it is
    the final ranking) comes first instead of in its place."""

    template_name = "soccer/standings/full.html"

    def get_context_data(self, **kwargs):
        league = self.league
        stages = shown_stages(self.staff, league)
        if league.league_type == League.Type.RESCUE:
            from rescue.views import _ranking_context

            cards = [_ranking_context(self.staff, league.tournament, s)[1] for s in stages]
        else:
            caps = self.staff.caps(league)
            cards = [_soccer_card(league, s, caps) for s in stages]
            final = [c for c in cards if c["is_final_table"]]
            cards = final + [c for c in cards if not c["is_final_table"]]
        return super().get_context_data(cards=cards, **kwargs)


class StageStandingsView(PublicOrMemberMixin, SoccerStageMixin, StageScopedMixin, TemplateView):
    """One soccer stage's table."""

    template_name = "soccer/standings/host.html"

    def get_context_data(self, **kwargs):
        card = _soccer_card(self.league, self.stage, self.staff.caps(self.league))
        return super().get_context_data(card=card, **kwargs)
