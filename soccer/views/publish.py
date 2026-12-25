"""The stage's publish table (``schedule.edit``): matches with checkboxes, then Publish,
Unpublish or Republish; a per-match "hide placeholders" switch; and the answer to the
"Publish this one too?" prompt. The rules live in ``soccer.publish.matches``."""

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.archive import TournamentArchived
from core.ids import parse_pks
from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.publish.bar import match_changes
from core.publish.state import CHANGED
from core.roles import Cap
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.publish.snapshot import published_view

ACTION_LABELS = {
    publishing.PUBLISH: "Published",
    publishing.UNPUBLISH: "Unpublished",
    publishing.REPUBLISH: "Republished",
}


def _row(match, published=None):
    home, away = match.home_label, match.away_label
    public = (match.public_home_label, match.public_away_label)
    return {
        "match": match,
        "state": match.publish_state,
        # What teams see now, for a match that differs from it.
        "published": published,
        "label": match.short_code,
        "home": home,
        "away": away,
        # The matchup as the public sees it once published, when it reads differently from the
        # staff one ("Opponent to be decided" for a match that hides its placeholders).
        "public": " vs ".join(public) if public != (home, away) else "",
        "open_slot": match.home_team_id is None or match.away_team_id is None,
        # A cancelled match that is already published stays selectable: its cancellation is an
        # unpublished change teams must be able to hear about.
        "publishable": not match.is_bye
        and (match.status != Match.Status.CANCELLED or match.is_published),
    }


class StagePublishView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, TemplateView):
    template_name = "soccer/publish.html"
    required_caps = Cap.SCHEDULE_EDIT

    def get_context_data(self, **kwargs):
        rounds = publishing.rounds_of(self.stage)
        changed = [m for _title, matches in rounds for m in matches if m.publish_state == CHANGED]
        seen = {v.pk: v for v in published_view(changed)}
        sections = [
            (title, [_row(m, seen.get(m.pk)) for m in matches]) for title, matches in rounds
        ]
        by_stage, _waiting = match_changes(self.tournament, self.tournament.leagues.values("pk"))
        flat = [row["match"] for _title, rows in sections for row in rows]
        return super().get_context_data(
            sections=sections,
            changes_count=len(changed),
            tournament_changes_count=sum(by_stage.values()),
            published_count=sum(1 for m in flat if m.is_published),
            internal_count=sum(1 for m in flat if not m.is_published),
            prompts=publishing.pending_prompts(self.stage),
            **kwargs,
        )

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action", "")
        if action == "selected":  # the split button: the verb dropdown picks what it does
            action = request.POST.get("verb", "")
        # ``match_ids``: a field called ``matches`` would shadow ``form.matches`` in the page's
        # other scripts (kbar.js and the results desk call it as a function).
        ids = parse_pks(request.POST.getlist("match_ids"))
        try:
            if action in ("prompt_yes", "prompt_no"):
                self._answer_prompt(action == "prompt_yes")
            elif action not in (*publishing.ACTIONS, "hide_placeholders", "show_placeholders"):
                messages.error(request, "Choose Publish, Unpublish or a placeholder setting.")
            elif not ids:
                messages.error(request, "Select at least one match first.")
            elif action in publishing.ACTIONS:
                self._set_visibility(ids, action)
            else:
                changed = publishing.set_hide_placeholders(
                    self.tournament,
                    ids,
                    action == "hide_placeholders",
                    actor=request.user,
                    stage=self.stage,
                )
                messages.success(request, f"Placeholder settings saved ({changed} changed).")
        except TournamentArchived:
            messages.error(request, "This tournament is archived.")
        return redirect(self.url("soccer:stage_publish"))

    def _answer_prompt(self, publish: bool):
        actor = self.request.user
        result = publishing.answer_prompt(self.tournament, self.stage, publish, actor=actor)
        if publish:
            messages.success(self.request, f"Published {result.changed} match(es).")
        else:
            messages.info(self.request, "Left internal: teams cannot see it yet.")

    def _set_visibility(self, ids, action):
        result = publishing.set_visibility(
            self.tournament, ids, action, actor=self.request.user, stage=self.stage
        )
        text = f"{ACTION_LABELS[action]} {result.changed} match(es)."
        if result.skipped:
            text += " Skipped: " + "; ".join(result.skipped[:8]) + "."
        messages.success(self.request, text)
