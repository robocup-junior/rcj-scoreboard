"""The Rescue Ranking page: Overall, Runs, Documents and Interviews, per league.

Committee and host only (``league.configure``). Overall orders the teams by the league's Overall graph
(``rescue.ranking_overall``) and publishes the result;
Runs sets how many runs count, how to aggregate them, and which rounds are public
(``rescue.publishing``). Documents and Interviews are shared tabs. Overall and Runs set a team's
place by hand, with a reason, or reset it to the computed one (``rescue.place_overrides``).
"""

from django.http import Http404
from django.views.generic import TemplateView

from core.concurrency import FORM_STALE, posted_token_matches
from core.models import League
from core.roles import Sport
from documents.graphs import overall
from documents.graphs.tab import ScoringGraphEditMixin, ScoringGraphListMixin
from documents.ranking_page import DocumentsTabMixin, RankingPageMixin
from interviews.ranking_page import InterviewsTabMixin
from rescue import place_overrides
from rescue.forms import RescuePublishingForm, RescueRankingConfigForm
from rescue.models import RUN_STAGE_TYPES, RescuePublishedRound, RescueRankingConfig
from rescue.publishing import (
    overall_published,
    publishing_of,
    save_published_rounds,
    set_overall_published,
    stage_rounds,
)
from rescue.ranking import compute_ranking, ranking_config
from rescue.ranking_overall import compute_overall
from rescue.ranking_stages import stage_key, stages_of

TABS = (
    ("overall", "Overall", "rescue:ranking_overall"),
    ("runs", "Runs", "rescue:ranking_runs"),
    ("documents", "Documents", "rescue:ranking_documents"),
    ("interviews", "Interviews", "rescue:ranking_interviews"),
    ("graph", "Scoring graph", "rescue:ranking_graph"),
)


class _RescueRanking(RankingPageMixin, TemplateView):
    sport = League.Type.RESCUE
    capability_sport = Sport.RESCUE
    tabs = TABS


class GraphView(ScoringGraphListMixin, _RescueRanking):
    """The Scoring graph tab: the leagues and where their graphs come from."""


class GraphEditView(ScoringGraphEditMixin, _RescueRanking):
    """The editor of one league's scoring graph."""


class OverallView(_RescueRanking):
    template_name = "rescue/ranking_page/overall.html"
    active_tab = "overall"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        cards = []
        for league in self.filtered(ctx):
            evaluation = overall.evaluate(league)
            ranking = compute_overall(league, evaluation)
            overrides = place_overrides.overall_overrides(league)
            place_overrides.with_tokens(place_overrides.apply(ranking.rows, overrides), overrides)
            cards.append(
                {
                    "league": league,
                    "overall": ranking,
                    "summary": self.overall_summary(league, evaluation),
                    "published": overall_published(league),
                }
            )
        ctx["cards"] = cards
        return ctx

    def act(self, request, action, league):
        if action in PLACE_ACTIONS and league is not None:
            return _place_override(self, request, league)
        if action in ("publish_overall", "unpublish_overall") and league is not None:
            published = action == "publish_overall"
            set_overall_published(league, published)
            return (
                None,
                "Overall ranking published." if published else "Overall ranking unpublished.",
            )
        raise Http404


def _publishing_prefix(league) -> str:
    return f"publish-{league.pk}"


#: The POST actions that set a place by hand or reset it to the computed one.
PLACE_ACTIONS = ("set_place", "reset_place")


def _place_override(view, request, league, stage=None) -> tuple[str | None, str]:
    """Set or reset a team's place in the league's Overall ranking or, with ``stage``, in that
    run stage's ranking: ``(error or None, confirmation text)``. A post from a page opened before
    the team's override changed sets ``view.stale_scores`` and saves nothing."""
    post = request.POST
    raw_team = post.get("team", "")
    team = league.teams.filter(pk=raw_team).first() if raw_team.isdecimal() else None
    if team is None:
        return "Choose a team of this league.", ""
    where = stage.name if stage is not None else "the Overall ranking"
    if stage is not None:
        current = place_overrides.stage_overrides(stage).get(team.pk)
    else:
        current = place_overrides.overall_overrides(league).get(team.pk)
    if not posted_token_matches(place_overrides.token(team, current), post):
        view.stale_scores = {
            "Team": team.name,
            "Ranking": where,
            "Place": "Reset to computed"
            if post.get("action") == "reset_place"
            else post.get("place", ""),
            "Reason": post.get("reason", ""),
        }
        return FORM_STALE, ""
    if post.get("action") == "reset_place":
        if stage is not None:
            done = place_overrides.reset_stage(stage, team)
        else:
            done = place_overrides.reset_overall(league, team)
        if done:
            return None, f"{team.name} is back to the computed place in {where}."
        return None, f"{team.name} was not overridden in {where}."
    try:
        place = int(post.get("place", "").strip())
    except ValueError:
        place = 0
    reason = post.get("reason", "").strip()
    if not 1 <= place <= place_overrides.MAX_PLACE:
        return "The place must be a whole number from 1 up.", ""
    if not reason:
        return "Say why in a short reason.", ""
    if stage is not None:
        place_overrides.set_stage(stage, team, place, reason, request.user)
    else:
        place_overrides.set_overall(league, team, place, reason, request.user)
    return None, f"{team.name} is shown in place {place} of {where} (overridden)."


def _run_stage(league, post):
    """The posted run stage of ``league``; 404 for any other."""
    stage = next(
        (
            s
            for s in stages_of(league)
            if s.stage_type in RUN_STAGE_TYPES and str(s.pk) == post.get("stage")
        ),
        None,
    )
    if stage is None:
        raise Http404
    return stage


class RunsView(_RescueRanking):
    template_name = "rescue/ranking_page/runs.html"
    active_tab = "runs"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        cards = []
        for league in self.filtered(ctx):
            stages = []
            for stage in stages_of(league):
                if stage.stage_type not in RUN_STAGE_TYPES:
                    continue
                config = ranking_config(stage)
                rows, mode, best_n = compute_ranking(stage, config=config)
                overrides = place_overrides.stage_overrides(stage)
                place_overrides.with_tokens(place_overrides.apply(rows, overrides), overrides)
                published = set(
                    RescuePublishedRound.objects.filter(stage=stage).values_list(
                        "round_id", flat=True
                    )
                )
                stages.append(
                    {
                        "stage": stage,
                        "form": RescueRankingConfigForm(
                            instance=config,
                            published=published,
                            prefix=stage_key(stage).replace(":", "-"),
                        ),
                        "rounds": [(r, r.pk in published) for r in stage_rounds(stage)],
                        "rows": rows,
                        "mean": mode == RescueRankingConfig.Counting.MEAN,
                        "best_n": best_n,
                    }
                )
            cards.append(
                {
                    "league": league,
                    "publishing_form": RescuePublishingForm(
                        instance=publishing_of(league), prefix=_publishing_prefix(league)
                    ),
                    "stages": stages,
                }
            )
        ctx["cards"] = cards
        return ctx

    def act(self, request, action, league):
        if action == "save_publishing" and league is not None:
            form = RescuePublishingForm(
                request.POST, instance=publishing_of(league), prefix=_publishing_prefix(league)
            )
            if not form.is_valid():
                if form.stale:
                    self.stale_form = form
                return "; ".join(msg for errors in form.errors.values() for msg in errors), ""
            form.save()
            self.saved_tokens = {form.add_prefix("token"): form.initial_token()}
            return None, "Saved"
        if action in PLACE_ACTIONS and league is not None:
            return _place_override(self, request, league, _run_stage(league, request.POST))
        if action != "save_runs" or league is None:
            raise Http404
        stage = _run_stage(league, request.POST)
        config = ranking_config(stage)
        form = RescueRankingConfigForm(
            request.POST, instance=config, prefix=stage_key(stage).replace(":", "-")
        )
        rounds = request.POST.getlist("published_rounds")
        if not form.is_valid():
            if form.stale:
                self.stale_form = form
                names = {str(r.pk): r.name for r in stage_rounds(stage)}
                self.stale_scores = {
                    "Published rounds": ", ".join(names.get(pk, pk) for pk in rounds) or "None"
                }
            return "; ".join(msg for errors in form.errors.values() for msg in errors), ""
        form.save()
        save_published_rounds(stage, rounds)
        self.saved_tokens = {form.add_prefix("token"): form.initial_token()}
        return None, "Saved"


class DocumentsView(DocumentsTabMixin, _RescueRanking):
    pass


class InterviewsView(InterviewsTabMixin, _RescueRanking):
    pass
