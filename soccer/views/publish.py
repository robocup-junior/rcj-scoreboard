"""The stage's publish table (``schedule.edit``): matches with checkboxes, then Publish,
Unpublish or Republish; a per-match "hide placeholders" switch; and the answer to the
"Publish this one too?" prompt. The rules live in ``soccer.publish.matches``."""

from django.contrib import messages
from django.shortcuts import redirect
from django.utils.formats import date_format
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import TemplateView

from core.archive import TournamentArchived
from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.models import tournament_tz
from core.roles import Cap
from soccer.models import Match
from soccer.publish import matches as publishing
from soccer.publish.snapshot import CHANGED, published_view


def _done_text(action, count) -> str:
    if action == publishing.PUBLISH:
        text = ngettext("Published %(count)s match(es).", "Published %(count)s match(es).", count)
    elif action == publishing.UNPUBLISH:
        text = ngettext(
            "Unpublished %(count)s match(es).", "Unpublished %(count)s match(es).", count
        )
    else:
        text = ngettext(
            "Republished %(count)s match(es).", "Republished %(count)s match(es).", count
        )
    return text % {"count": count}


def _seen_text(published, tz) -> str:
    """What teams see now, for a match that differs from it: time, field and matchup."""
    if published.scheduled_start:
        parts = [date_format(published.scheduled_start.astimezone(tz), "D H:i T")]
    else:
        parts = [_("no time")]
    if published.field:
        parts.append(published.field.name)
    matchup = (
        _("%(home)s vs %(away)s (cancelled)")
        if published.status == Match.Status.CANCELLED
        else _("%(home)s vs %(away)s")
    )
    parts.append(
        matchup % {"home": published.public_home_label, "away": published.public_away_label}
    )
    return ", ".join(parts)


def _row(match, tz, published=None):
    home, away = match.home_label, match.away_label
    public = (match.public_home_label, match.public_away_label)
    return {
        "match": match,
        "state": match.publish_state,
        "seen": _seen_text(published, tz) if published else "",
        "label": match.code.partition(":")[2] or match.code,
        "home": home,
        "away": away,
        # The matchup as the public sees it once published, when it reads differently from the
        # staff one ("Opponent to be decided" for a match that hides its placeholders, PB-018).
        "public": _("%(home)s vs %(away)s") % {"home": public[0], "away": public[1]}
        if public != (home, away)
        else "",
        "open_slot": match.home_team_id is None or match.away_team_id is None,
        # A cancelled match that is already published stays selectable: its cancellation is an
        # unpublished change teams must be able to hear about (P-4).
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
        tz = tournament_tz(self.tournament)
        sections = [
            (title, [_row(m, tz, seen.get(m.pk)) for m in matches]) for title, matches in rounds
        ]
        flat = [row["match"] for _title, rows in sections for row in rows]
        return super().get_context_data(
            sections=sections,
            changes_count=len(changed),
            tournament_changes_count=publishing.changed_count(self.tournament),
            published_count=sum(1 for m in flat if m.is_published),
            internal_count=sum(1 for m in flat if not m.is_published),
            prompts=publishing.pending_prompts(self.stage),
            **kwargs,
        )

    def _back(self):
        return redirect(self.url("soccer:stage_publish", pk=self.stage.pk))

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action", "")
        if action == "selected":  # the split button: the verb dropdown picks what it does
            action = request.POST.get("verb", "")
        # ``match_ids``: a field called ``matches`` would shadow ``form.matches`` in the page's
        # other scripts (kbar.js and the results desk call it as a function). ``matches`` is
        # still read, for older callers.
        raw_ids = [*request.POST.getlist("match_ids"), *request.POST.getlist("matches")]
        ids = [int(raw) for raw in raw_ids if raw.isdigit()]
        try:
            if action in ("prompt_yes", "prompt_no"):
                result = publishing.answer_prompt(
                    self.tournament, self.stage, action == "prompt_yes", actor=request.user
                )
                if action == "prompt_yes":
                    messages.success(request, _done_text(publishing.PUBLISH, result.changed))
                else:
                    messages.info(request, _("Left internal: teams cannot see it yet."))
            elif action in ("hide_placeholders", "show_placeholders"):
                if not ids:
                    messages.error(request, _("Select at least one match first."))
                else:
                    changed = publishing.set_hide_placeholders(
                        self.tournament,
                        ids,
                        action == "hide_placeholders",
                        actor=request.user,
                        stage=self.stage,
                    )
                    messages.success(
                        request,
                        ngettext(
                            "Placeholder settings saved (%(count)s changed).",
                            "Placeholder settings saved (%(count)s changed).",
                            changed,
                        )
                        % {"count": changed},
                    )
            elif action in publishing.ACTIONS:
                if not ids:
                    messages.error(request, _("Select at least one match first."))
                else:
                    result = publishing.set_visibility(
                        self.tournament, ids, action, actor=request.user, stage=self.stage
                    )
                    text = _done_text(action, result.changed)
                    if result.skipped:
                        text += " " + _("Skipped: %(matches)s.") % {
                            "matches": "; ".join(result.skipped[:8])
                        }
                    messages.success(request, text)
            else:
                messages.error(request, _("Choose Publish, Unpublish or a placeholder setting."))
        except TournamentArchived:
            messages.error(request, _("This tournament is archived."))
        return self._back()
