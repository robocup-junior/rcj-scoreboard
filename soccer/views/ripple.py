"""Ripple preview and apply for multi-select shifts (``schedule.edit``, #388 B6).

The stage schedule posts its selection here. The page shows what the shift would collide with;
the host pulls colliding matches into the shift or leaves them flagged, then applies. Applying
goes through ``change_schedule`` under the tournament lock, with the previewed collisions as
accepted problems and the flagged matches' versions checked, so a match changed in between
refuses the whole shift.
"""

import datetime

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views import View

from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.roles import Cap
from soccer.models import Match
from soccer.schedule import ripple
from soccer.schedule import warnings as registry
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule
from soccer.schedule.forms import ShiftMinutesForm
from soccer.services.match_writes import parse_version
from soccer.views.schedule import stage_schedule_url


def _kind_lines(result) -> list[str]:
    """One line per warning kind in the preview: "Dangerously close to the team's previous/next match: 2"."""
    counts: dict[str, int] = {}
    for collision in result.collisions:
        counts[collision.kind] = counts.get(collision.kind, 0) + 1
    return [
        registry.sentence(kind) if kind == registry.PLAYED_MATCH else f"{registry.name(kind)}: {n}"
        for kind, n in counts.items()
    ]


class StageRippleView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    required_caps = Cap.SCHEDULE_EDIT

    def allowed(self, match) -> bool:
        return Cap.SCHEDULE_EDIT in self.staff.caps(match.stage.league)

    def selection(self):
        selection = {}
        for raw in self.request.POST.getlist("matches"):
            version = parse_version({"version": self.request.POST.get(f"version_{raw}")})
            if not raw.isdigit() or version is None or int(raw) in selection:
                return None
            selection[int(raw)] = version
        return selection or None

    def render_preview(self, selection, minutes, result, *, errors=(), status=200):
        rows = []
        for collision in result.collisions:
            other = collision.other
            rows.append(
                {
                    "collision": collision,
                    "label": registry.name(collision.kind),
                    "can_pull": other is not None
                    and ripple.movable(other)
                    and other.pk not in selection
                    and self.allowed(other),
                    "foreign": other is not None and not self.allowed(other),
                }
            )
        return render(
            self.request,
            "soccer/ripple_preview.html",
            self.get_context_data(
                selection=selection,
                versions=sorted(selection.items()),
                minutes=minutes,
                ripple=result,
                ripple_level=result.level,
                ripple_kinds=sorted({c.kind for c in result.collisions}),
                ripple_lines=_kind_lines(result),
                rows=rows,
                preview_errors=[*result.errors, *errors],
                back_url=stage_schedule_url(self.stage),
                tz_name=self.tournament.timezone,
                pullable=[m for m in result.pullable if m.pk not in selection and self.allowed(m)],
            ),
            status=status,
        )

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action", "preview")
        if action == "apply":
            return self.apply(request)
        form = ShiftMinutesForm(request.POST)
        selection = self.selection()
        if not form.is_valid() or selection is None:
            messages.error(
                request,
                "Select one or more matches, each once, and a shift in steps of 5 minutes.",
            )
            return redirect(stage_schedule_url(self.stage))
        minutes = form.cleaned_data["minutes"]
        if action.startswith("add:") and (raw := action.removeprefix("add:")).isdigit():
            added = Match.objects.filter(
                pk=int(raw), stage__league__tournament=self.tournament
            ).select_related("stage__league")
            for match in added:
                if self.allowed(match) and ripple.movable(match):
                    selection[match.pk] = match.version
        if action == "expand":
            selection, result = ripple.expand(self.stage, selection, minutes, allowed=self.allowed)
        else:
            result = ripple.preview(self.stage, selection, minutes)
        errors = []
        for move in result.moves:
            if not self.allowed(move.match):
                errors.append(f"{move.match.code}: you may not change this league's schedule.")
        return self.render_preview(selection, minutes, result, errors=errors)

    def apply(self, request):
        try:
            data = ripple.load_token(request.POST.get("token", ""))
            if data["t"] != self.tournament.pk:
                raise ScheduleChangeError(["This preview belongs to another tournament."])
            rows = {
                m.pk: m
                for m in Match.objects.filter(
                    pk__in=[move[0] for move in data["moves"]],
                    stage__league__tournament=self.tournament,
                ).select_related("stage__league__tournament__schedule_template", "field")
            }
            red = {
                registry.TEAM_OVERLAP: "A team would play two matches at once.",
                registry.PLAYED_MATCH: registry.sentence(registry.PLAYED_MATCH),
            }
            for _pk, kind in data["accepted"]:
                if kind in red and request.POST.get("confirm_red") != "1":
                    # The red level: only its own button applies it.
                    raise ScheduleChangeError([f"{red[kind]} Preview the shift again to confirm."])
            if data["accepted"] and "1" not in (
                request.POST.get("confirm_blocked"),
                request.POST.get("confirm_red"),
            ):
                # Whatever is left flagged was shown with a confirm button: a scripted POST
                # does not skip it.
                raise ScheduleChangeError(
                    ["Some problems are left flagged. Preview the shift again and confirm it."]
                )
            changes = []
            for pk, version, start, field_pk in data["moves"]:
                match = rows.get(pk)
                if match is None or not self.allowed(match):
                    raise ScheduleChangeError(["You may not change one of these matches."])
                changes.append(
                    ScheduleChange(
                        match, version, datetime.datetime.fromisoformat(start), match.field
                    )
                )
                if match.field_id != field_pk:
                    raise ScheduleChangeError(
                        [f"{match.code} changed. Preview the shift again."], stale=True
                    )
            change_schedule(
                changes,
                actor=request.user,
                accepted_problems={(pk, kind) for pk, kind in data["accepted"]},
                expected_versions=dict(data["watched"]),
                check_grid=True,
                confirm_grid=data.get("confirm_grid", False),
            )
        except ScheduleChangeError as exc:
            messages.error(request, " ".join(exc.errors))
            return redirect(stage_schedule_url(self.stage))
        flagged = len(data["accepted"])
        messages.success(
            request,
            f"Shifted {len(changes)} match{'es' if len(changes) != 1 else ''}"
            + (
                f", {flagged} problem{'s' if flagged != 1 else ''} left flagged."
                if flagged
                else "."
            ),
        )
        return redirect(stage_schedule_url(self.stage))
