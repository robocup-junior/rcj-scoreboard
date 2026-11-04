"""The stage's publish table (``schedule.edit``): matches with checkboxes, then Publish,
Unpublish or Republish; a per-match "hide placeholders" switch; and the answer to the
"Publish this one too?" prompt. The rules live in ``soccer.publishing``."""

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.archive import TournamentArchived
from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.roles import Cap
from soccer import publishing
from soccer.models import Match
from soccer.published import CHANGED, published_view

ACTION_LABELS = {
    publishing.PUBLISH: "Published",
    publishing.UNPUBLISH: "Unpublished",
    publishing.REPUBLISH: "Republished",
}


def _row(match, published=None):
    return {
        "match": match,
        "state": match.publish_state,
        # What teams see now, for a match that differs from it.
        "published": published,
        "label": match.code.partition(":")[2] or match.code,
        "home": match.home_label,
        "away": match.away_label,
        "open_slot": match.home_team_id is None or match.away_team_id is None,
        "publishable": not match.is_bye and match.status != Match.Status.CANCELLED,
    }


def _pending(row) -> bool:
    """Something to publish: an internal match, or a published one with unpublished changes."""
    return row["publishable"] and (not row["match"].is_published or row["state"] == CHANGED)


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
        flat = [row["match"] for _title, rows in sections for row in rows]
        return super().get_context_data(
            sections=sections,
            # (index, title, pending count) per round: the buttons "Publish all (N)".
            round_changes=[
                (i, title, sum(1 for row in rows if _pending(row)))
                for i, (title, rows) in enumerate(sections)
            ],
            pending_count=sum(1 for _title, rows in sections for row in rows if _pending(row)),
            changes_count=len(changed),
            tournament_changes_count=publishing.changed_count(self.tournament),
            published_count=sum(1 for m in flat if m.is_published),
            internal_count=sum(1 for m in flat if not m.is_published),
            prompts=publishing.pending_prompts(self.stage),
            **kwargs,
        )

    def _back(self):
        return redirect(self.url("soccer:stage_publish", pk=self.stage.pk))

    def _publish_all(self, request, action):
        """``publish_all`` (the stage) or ``publish_all_round_<i>``: publish every pending change
        in that scope: internal matches and published matches with unpublished changes."""
        scope = action.removeprefix("publish_all")
        rounds = publishing.rounds_of(self.stage)
        if scope == "":
            matches = [m for _title, ms in rounds for m in ms]
        elif scope.startswith("_round_") and scope[7:].isdigit() and int(scope[7:]) < len(rounds):
            matches = rounds[int(scope[7:])][1]
        else:
            messages.error(request, "That round no longer exists.")
            return
        ids = [m.pk for m in matches if _pending(_row(m))]
        if not ids:
            messages.info(request, "Nothing is waiting to be published there.")
            return
        result = publishing.set_visibility(
            self.tournament, ids, publishing.PUBLISH, actor=request.user, stage=self.stage
        )
        messages.success(request, f"Published {result.changed} match(es).")

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action", "")
        ids = [int(raw) for raw in request.POST.getlist("matches") if raw.isdigit()]
        try:
            if action in ("prompt_yes", "prompt_no"):
                result = publishing.answer_prompt(
                    self.tournament, self.stage, action == "prompt_yes", actor=request.user
                )
                if action == "prompt_yes":
                    messages.success(request, f"Published {result.changed} match(es).")
                else:
                    messages.info(request, "Left internal: teams cannot see it yet.")
            elif action == "hide_placeholders":
                shown = [int(raw) for raw in request.POST.getlist("row") if raw.isdigit()]
                hidden = {int(raw) for raw in request.POST.getlist("hide") if raw.isdigit()}
                changed = publishing.set_hide_placeholders(
                    self.tournament, [i for i in shown if i in hidden], True, actor=request.user
                ) + publishing.set_hide_placeholders(
                    self.tournament,
                    [i for i in shown if i not in hidden],
                    False,
                    actor=request.user,
                )
                messages.success(request, f"Placeholder settings saved ({changed} changed).")
            elif action.startswith("publish_all"):
                self._publish_all(request, action)
            elif action in publishing.ACTIONS:
                if not ids:
                    messages.error(request, "Select at least one match first.")
                else:
                    result = publishing.set_visibility(
                        self.tournament, ids, action, actor=request.user, stage=self.stage
                    )
                    text = f"{ACTION_LABELS[action]} {result.changed} match(es)."
                    if result.skipped:
                        text += " Skipped: " + "; ".join(result.skipped[:8]) + "."
                    messages.success(request, text)
            else:
                messages.error(request, "Choose Publish, Unpublish or Republish.")
        except TournamentArchived:
            messages.error(request, "This tournament is archived.")
        return self._back()
