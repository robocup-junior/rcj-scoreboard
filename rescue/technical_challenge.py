"""Technical Challenge: a single per-team score feeding
``RescueRankingConfig.Mode.GAMES_DOCUMENT_CHALLENGE``.

Source (CMS migration plan Phase 3 gap, closed here): ``models/
competition.js``'s ``technicalChallenge`` collection -- one row per
(competition, team), a bare ``score`` Number (default 0, auto-created
alongside every team, ``routes/api/teams.js``'s "TEMP 2024 IMPL"). Judges
edit it via ``PUT /api/technicalChallenge/:id`` (``routes/api/
technicalChallenge.js``). Ranking blends it in via
``getTechnicalChallengeScore`` (``routes/api/ranking.js:833-858``):
normalized per league by dividing by the league's max raw score (a league
where every raw score is 0 normalizes *everyone* to 1 -- a real source
quirk-to-keep, not "fixed" here), then ``GAMES_DOCUMENT_CHALLENGE`` computes
``0.6 * gameSum.normalizedScoreMean + 0.2 * document.score + 0.2 *
technicalChallenge`` (see ``rescue.ranking.compute_ranking``).

Scoreboard difference: the source keys ``TechnicalChallenge`` off
(competition, team) with no stage concept at all -- a competition maps
1:1 to one of this port's leagues. This port anchors the score-entry
screen to a dedicated Stage (``RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE``,
created the same Host-only way as a Line/Maze/Simulation "Main
competition" stage) so it shows up in the league's Stages list and reuses
the existing stage-scoped URL/permission plumbing -- but the model itself
stays ``(stage, team)``-scoped, mirroring ``RescueRun``, not folded into
``core.Team`` or a league-singleton config row. A league is expected to
have at most one such stage in practice (mirroring the source's one
technicalChallenge screen per competition); if a host creates more than
one, scores are summed per team across all of them when blended into
ranking, and each stage keeps its own independent score-entry table.

Unlike the source, there is no auto-created ``score: 0`` row per team --
a missing row is treated as raw score 0 for normalization purposes
(equivalent result, no extra row to keep in sync with team CRUD).
"""

from decimal import Decimal

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.http import Http404
from django.shortcuts import redirect, render
from django.views.generic import View

from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from rescue.constants import RESCUE_APP_LABEL, RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE


class RescueTechnicalChallengeScore(models.Model):
    """One team's raw Technical Challenge score within one Technical
    challenge stage. ``score`` is host/editor-entered, not computed."""

    stage = models.ForeignKey(
        "core.Stage",
        on_delete=models.CASCADE,
        related_name="rescue_technical_challenge_scores",
    )
    team = models.ForeignKey(
        "core.Team",
        on_delete=models.CASCADE,
        related_name="rescue_technical_challenge_scores",
    )
    score = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal(0))
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["stage", "team__name"]
        constraints = [
            models.UniqueConstraint(
                fields=["stage", "team"], name="rescue_tc_score_stage_team_uniq"
            ),
        ]

    def __str__(self):
        return f"{self.stage}: {self.team} = {self.score}"

    def clean(self):
        super().clean()
        if self.stage_id and (
            self.stage.league_app != RESCUE_APP_LABEL
            or self.stage.stage_type != RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
        ):
            raise ValidationError(
                {"stage": "Technical Challenge scores require a Technical challenge stage."}
            )
        if self.team_id and self.stage_id and self.team.league_id != self.stage.league_id:
            raise ValidationError({"team": "Team must belong to the stage's league."})


def compute_technical_challenge_scores(stage):
    """Return ``{team_id: {"raw": Decimal, "score": Decimal}}`` for every
    team in ``stage.league``, normalized against the max raw score across
    the league's teams -- ports ``getTechnicalChallengeScore``
    (``routes/api/ranking.js:833-858``) exactly, including teams with no
    score row yet (raw 0) and the "every raw score is zero -> everyone
    normalizes to 1" quirk-to-keep."""
    teams = list(stage.league.teams.all())
    raw_by_team = {
        row.team_id: row.score for row in RescueTechnicalChallengeScore.objects.filter(stage=stage)
    }
    raws = {team.id: raw_by_team.get(team.id, Decimal(0)) for team in teams}
    max_score = max(raws.values(), default=Decimal(0))
    result = {}
    for team in teams:
        raw = raws[team.id]
        normalized = Decimal(1) if max_score == 0 else (raw / max_score)
        result[team.id] = {"raw": raw, "score": normalized}
    return result


def compute_league_technical_challenge_scores(league):
    """Return ``{team_id: {"raw": Decimal, "score": Decimal}}`` summed
    across every Technical challenge stage in ``league`` (normally at most
    one). ``score`` is 0..1 normalized per stage, ready to blend into
    ``GAMES_DOCUMENT_CHALLENGE``; a league without such a stage yields
    an empty dict."""
    stages = league.stages.filter(
        league_app=RESCUE_APP_LABEL, stage_type=RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
    )
    totals = {}
    for stage in stages:
        for team_id, entry in compute_technical_challenge_scores(stage).items():
            total = totals.setdefault(team_id, {"raw": Decimal(0), "score": Decimal(0)})
            total["raw"] += entry["raw"]
            total["score"] += entry["score"]
    return totals


class RescueTechnicalChallengeScoreForm(forms.Form):
    """Dynamically-keyed bulk form: one ``DecimalField`` per team,
    ``score_<team_id>``. Built per-request against the stage's current
    team roster instead of a ModelForm/formset, since there is exactly
    one row-shaped field (score) and no per-row add/remove."""

    def __init__(self, *args, teams, **kwargs):
        super().__init__(*args, **kwargs)
        self.teams = list(teams)
        for team in self.teams:
            self.fields[f"score_{team.id}"] = forms.DecimalField(
                label=team.name,
                max_digits=10,
                decimal_places=2,
                min_value=Decimal(0),
                required=False,
                initial=Decimal(0),
            )


class RescueTechnicalChallengeScoreView(CapabilityRequiredMixin, StageScopedMixin, View):
    """Host/editor score-entry table: every team in the stage's league,
    one editable raw-score field each, saved in a single POST."""

    required_caps = Cap.RESULTS_ENTER

    template_name = "rescue/technical_challenge.html"

    def _require_stage(self):
        stage = self.stage
        if stage.league_app != RESCUE_APP_LABEL or (
            stage.stage_type != RESCUE_STAGE_TYPE_TECHNICAL_CHALLENGE
        ):
            raise Http404
        return stage

    def _teams(self, stage):
        return list(stage.league.teams.order_by("name"))

    def get(self, request, *args, **kwargs):
        stage = self._require_stage()
        teams = self._teams(stage)
        existing = {
            row.team_id: row.score
            for row in RescueTechnicalChallengeScore.objects.filter(stage=stage)
        }
        form = RescueTechnicalChallengeScoreForm(
            teams=teams,
            initial={f"score_{team.id}": existing.get(team.id, Decimal(0)) for team in teams},
        )
        return render(request, self.template_name, self._context(stage, teams, form))

    def post(self, request, *args, **kwargs):
        stage = self._require_stage()
        teams = self._teams(stage)
        form = RescueTechnicalChallengeScoreForm(request.POST, teams=teams)
        if form.is_valid():
            with transaction.atomic():
                for team in teams:
                    value = form.cleaned_data.get(f"score_{team.id}") or Decimal(0)
                    RescueTechnicalChallengeScore.objects.update_or_create(
                        stage=stage, team=team, defaults={"score": value}
                    )

            messages.success(request, "Technical Challenge scores saved.")
            return redirect(
                "rescue:stage_technical_challenge",
                slug=self.tournament.slug,
                abbrev=stage.league.abbrev,
                pk=stage.pk,
            )
        return render(request, self.template_name, self._context(stage, teams, form), status=400)

    def _context(self, stage, teams, form):
        rows = [(team, form[f"score_{team.id}"]) for team in teams]
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "teams": teams,
            "form": form,
            "rows": rows,
        }
