"""The Rescue Ranking page: Overall, Runs, Documents and Interviews, per league.

Committee and host only (``league.configure``). Overall orders the teams by the league's Overall graph
(``rescue.ranking_overall``) and publishes the result;
Runs sets how many runs count, how to aggregate them, and which rounds are public
(``rescue.publishing``). Documents and Interviews are shared tabs. Overall and Runs set a team's
place by hand, with a reason, or reset it to the computed one (``rescue.place_overrides``).
"""

from django.http import Http404

from core.concurrency import FORM_STALE, posted_token_matches
from core.models import League
from documents.ranking_page import RankingPage
from rescue.forms import RescuePublishingForm, RescueRankingConfigForm
from rescue.models import RUN_STAGE_TYPES, RescuePublishedRound
from rescue.place_overrides import (
    MAX_PLACE,
    OverallPlaces,
    StagePlaces,
    staff_overall,
    staff_ranking,
)
from rescue.publishing import (
    overall_published,
    publishing_of,
    save_published_rounds,
    set_overall_published,
    stage_rounds,
)
from rescue.ranking import ranking_config
from rescue.ranking_stages import stage_key, stages_of


def _publishing_prefix(league) -> str:
    return f"publish-{league.pk}"


class PlaceActions:
    """The two actions that set a team's place in a ranking by hand, or reset it to the computed
    one. A view says which ranking the post is about (``places``)."""

    def places(self, request, league) -> StagePlaces | OverallPlaces:
        raise NotImplementedError

    def do_set_place(self, request, league):
        return self._override(request, league, reset=False)

    def do_reset_place(self, request, league):
        return self._override(request, league, reset=True)

    def _override(self, request, league, *, reset):
        places = self.places(request, league)
        post = request.POST
        raw_team = post.get("team", "")
        team = league.teams.filter(pk=raw_team).first() if raw_team.isdecimal() else None
        if team is None:
            return self.refused("Choose a team of this league.")
        where = places.name
        if not posted_token_matches(places.token(team), post):
            draft = {
                "Team": team.name,
                "Ranking": where,
                "Place": "Reset to computed" if reset else post.get("place", ""),
                "Reason": post.get("reason", ""),
            }
            return self.stale(FORM_STALE, draft)
        if reset:
            if places.reset(team):
                return self.saved(f"{team.name} is back to the computed place in {where}.")
            return self.saved(f"{team.name} was not overridden in {where}.")
        try:
            place = int(post.get("place", "").strip())
        except ValueError:
            place = 0
        reason = post.get("reason", "").strip()
        if not 1 <= place <= MAX_PLACE:
            return self.refused("The place must be a whole number from 1 up.")
        if not reason:
            return self.refused("Say why in a short reason.")
        places.set(team, place, reason, request.user)
        return self.saved(f"{team.name} is shown in place {place} of {where} (overridden).")


class OverallView(PlaceActions, RankingPage):
    sport = League.Type.RESCUE
    template_name = "rescue/ranking_page/overall.html"
    active_tab = "overall"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        cards = []
        for league in self.filtered(ctx):
            ranking = staff_overall(league)
            cards.append(
                {
                    "league": league,
                    "overall": ranking,
                    "summary": self.overall_summary(league, ranking.evaluated),
                    "published": overall_published(league),
                }
            )
        ctx["cards"] = cards
        return ctx

    def places(self, request, league):
        return OverallPlaces(league)

    def do_publish_overall(self, request, league):
        set_overall_published(league, True)
        return self.saved("Overall ranking published.")

    def do_unpublish_overall(self, request, league):
        set_overall_published(league, False)
        return self.saved("Overall ranking unpublished.")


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


class RunsView(PlaceActions, RankingPage):
    sport = League.Type.RESCUE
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
                ranking = staff_ranking(stage)
                published = set(
                    RescuePublishedRound.objects.filter(stage=stage).values_list(
                        "round_id", flat=True
                    )
                )
                stages.append(
                    {
                        "stage": stage,
                        "form": RescueRankingConfigForm(
                            instance=ranking.config,
                            published=published,
                            prefix=stage_key(stage).replace(":", "-"),
                        ),
                        "rounds": [(r, r.pk in published) for r in stage_rounds(stage)],
                        "rows": ranking.rows,
                        "mean": ranking.config.mean,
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

    def places(self, request, league):
        return StagePlaces(_run_stage(league, request.POST))

    def do_save_publishing(self, request, league):
        form = RescuePublishingForm(
            request.POST, instance=publishing_of(league), prefix=_publishing_prefix(league)
        )
        if not form.is_valid():
            return self._refused(form)
        form.save()
        return self._saved(form)

    def do_save_runs(self, request, league):
        stage = _run_stage(league, request.POST)
        form = RescueRankingConfigForm(
            request.POST,
            instance=ranking_config(stage),
            prefix=stage_key(stage).replace(":", "-"),
        )
        rounds = request.POST.getlist("published_rounds")
        if not form.is_valid():
            names = {str(r.pk): r.name for r in stage_rounds(stage)}
            picked = ", ".join(names.get(pk, pk) for pk in rounds) or "None"
            return self._refused(form, {"Published rounds": picked})
        form.save()
        save_published_rounds(stage, rounds)
        return self._saved(form)

    def _saved(self, form):
        return self.saved("Saved", {form.add_prefix("token"): form.initial_token()})

    def _refused(self, form, settings=None):
        error = "; ".join(msg for errors in form.errors.values() for msg in errors)
        return self.stale(error, settings, form) if form.stale else self.refused(error)
