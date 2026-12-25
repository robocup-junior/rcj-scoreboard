"""Technical Challenge: a single score per team, entered by hand; one part of the league's Overall
ranking, which reads it as a share of the stage's best (``rescue.ranking_stages.stage_values``).

The scores belong to a stage of their own type. A league may have several such stages; each keeps its
own score table and is its own part of the Overall ranking, with its own weight in the scoring graph.
A team without a row has no score yet, and the Overall ranking lists it as incomplete.
"""

from decimal import Decimal
from functools import cached_property

from django import forms
from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.generic import View

from core.archive_views import TournamentLockedPostMixin
from core.concurrency import TokenFormMixin
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from rescue.constants import RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
from rescue.models import RescueTechnicalChallengeScore
from rescue.ranking_stages import technical_challenge_scores
from rescue.views.base import RescueStagePage


class RescueTechnicalChallengeScoreForm(TokenFormMixin, forms.Form):
    """One field per team of the league, ``score_<team id>``."""

    token_required = False
    use_version = False

    def token_values(self, obj):
        return {"team_scores": self.initial}

    def __init__(self, *args, stage, teams, **kwargs):
        self.instance = stage
        super().__init__(*args, **kwargs)
        for team in teams:
            self.fields[f"score_{team.id}"] = forms.DecimalField(
                label=team.name,
                max_digits=10,
                decimal_places=2,
                min_value=Decimal(0),
                required=False,
            )


class RescueTechnicalChallengeScoreView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, RescueStagePage, View
):
    """Score-entry table: every team in the stage's league,
    one editable raw-score field each, saved in a single POST. A blank field is no score (the team
    has no row), not a score of 0."""

    required_caps = Cap.RESULTS_ENTER
    stage_types = frozenset({RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE})
    template_name = "rescue/technical_challenge.html"

    @cached_property
    def teams(self):
        return list(self.league.teams.order_by("name"))

    def _form(self, data=None):
        # The tournament lock covers this query and all score writes on POST.
        existing = technical_challenge_scores(self.stage)
        return RescueTechnicalChallengeScoreForm(
            data,
            stage=self.stage,
            teams=self.teams,
            initial={f"score_{team.id}": existing.get(team.id) for team in self.teams},
        )

    def get(self, request, *args, **kwargs):
        return self._page(self._form())

    def locked_post(self, request, *args, **kwargs):
        form = self._form(request.POST)
        if not form.is_valid():
            return self._page(form, status=form.invalid_status)
        for team in self.teams:
            value = form.cleaned_data[f"score_{team.id}"]
            scores = RescueTechnicalChallengeScore.objects
            if value is None:
                scores.filter(stage=self.stage, team=team).delete()
            else:
                scores.update_or_create(stage=self.stage, team=team, defaults={"score": value})
        messages.success(request, "Technical Challenge scores saved.")
        return redirect(self.url("rescue:stage_technical_challenge"))

    def _page(self, form, status=200):
        rows = [(team, form[f"score_{team.id}"]) for team in self.teams]
        context = self.page_context(form=form, rows=rows)
        return render(self.request, self.template_name, context, status=status)
