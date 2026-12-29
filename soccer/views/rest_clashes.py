"""Rest-clash resolution (``schedule.edit``): ranked slots for a match that only fits by
breaking a team's rest, plus the schedule problems the scan finds (#388 B4b).

Nothing is placed until the host confirms one option; the confirmation goes through
``change_schedule`` with only that match's rest warning accepted, and is logged on the match.
"""

import datetime

from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.translation import gettext as _
from django.views import View

from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin
from core.models import Field
from core.roles import Cap
from soccer.models import Match
from soccer.schedule import problems as schedule_problems
from soccer.schedule import warnings as registry
from soccer.schedule.autoplace import _pick_referees
from soccer.schedule.changes import ScheduleChange, ScheduleChangeError, change_schedule
from soccer.schedule.occupancy import _build_preload, _ref_eligible_for_slot
from soccer.schedule.rest_resolution import rest_clashes
from soccer.schedule.timing import effective_match_duration, referees_per_match_for
from soccer.services.match_writes import parse_version
from soccer.views.schedule import schedule_url


def rest_clashes_url(stage):
    return reverse(
        "soccer:stage_rest_clashes",
        kwargs={
            "slug": stage.league.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
        },
    )


class StageRestClashesView(CapabilityRequiredMixin, SoccerStageMixin, StageScopedMixin, View):
    required_caps = Cap.SCHEDULE_EDIT

    def stage_problems(self):
        return [
            {
                "label": registry.name(problem.kind),
                "kind": problem.kind,
                "match": problem.match,
                "other": problem.other,
                "detail": problem.detail,
                "url": schedule_url(problem.match),
            }
            for problem in schedule_problems.detect(self.tournament, self.stage)
        ]

    def render_page(self, *, errors=(), status=200, confirmation=None, confirm_match_id=None):
        error = ""
        clashes = []
        try:
            clashes = rest_clashes(self.stage)
        except (
            ValueError
        ) as exc:  # no schedule template, bad timezone: the same refusals as auto-place
            error = str(exc)
        template = getattr(self.tournament, "schedule_template", None)
        return render(
            self.request,
            "soccer/rest_clashes.html",
            self.get_context_data(
                clashes=clashes,
                problems=self.stage_problems(),
                clash_error=error,
                clash_errors=errors,
                confirmation=confirmation,
                confirm_match_id=confirm_match_id,
                template=template,
                rest_minutes=template.rest_threshold_minutes if template else None,
                tz_name=self.tournament.timezone,
                settings_url=reverse(
                    "tournament:schedule_settings", kwargs={"slug": self.tournament.slug}
                ),
            ),
            status=status,
        )

    def get(self, request, *args, **kwargs):
        return self.render_page()

    def is_offered(self, match, start, pitch) -> bool:
        """The posted slot is one of the options the page offers for this match."""
        return any(
            clash.match.pk == match.pk and option.start == start and option.field.pk == pitch.pk
            for clash in rest_clashes(self.stage)
            for option in clash.options
        )

    def post(self, request, *args, **kwargs):
        if request.POST.get("confirm") != "1":
            return self.render_page(
                errors=[
                    _("Nothing was scheduled. Choose Schedule it anyway on one of the options.")
                ]
            )
        match = get_object_or_404(
            Match.objects.select_related("stage__league__tournament__schedule_template"),
            pk=parse_pk(request.POST.get("match")) or 0,
            stage=self.stage,
        )
        version = parse_version(request.POST)
        try:
            start = datetime.datetime.fromisoformat(request.POST.get("start", ""))
        except ValueError:
            start = None
        pitch = Field.objects.filter(
            pk=parse_pk(request.POST.get("field")) or 0,
            tournament=self.tournament,
            group=Field.Group.SOCCER,
        ).first()
        if version is None or start is None or start.tzinfo is None or pitch is None:
            return self.render_page(errors=[_("Reload this page before trying again.")], status=400)
        try:
            if not self.is_offered(match, start, pitch):
                return self.render_page(
                    errors=[
                        _("That option is not offered any more. Choose one of the options below.")
                    ],
                    status=409,
                )
            state = _build_preload(self.stage, exclude_match_ids=[match.pk])
            count = referees_per_match_for(self.stage)[0]
            # Referees already on the match stay; a machine pick only fills what is missing,
            # and it is not pinned, so "Re-plan unpinned" can still move it.
            kept = [row.referee for row in match.match_referees.select_related("referee__person")]
            kept_ids = {ref.pk for ref in kept}
            picks = [ref for ref, _role in _pick_referees(match, start, state, count)]
            fill = [ref for ref in picks if ref.pk not in kept_ids][: max(count - len(kept), 0)]
            # A kept referee who cannot work the new slot does not block it: the host's
            # confirmation covers it, the assignment stays and an amber warning names them.
            duration = effective_match_duration(match)
            unavailable = [
                ref
                for ref in kept
                if not _ref_eligible_for_slot(
                    ref, match, start, duration, state, ignore_conflicts=True
                )
            ]
            accepted = {(match.pk, schedule_problems.TEAM_REST)}
            if unavailable:
                accepted.add((match.pk, schedule_problems.REFEREE_OVERLAP))
            change_schedule(
                [ScheduleChange(match, version, start, pitch, kept + fill, pin_referees=False)],
                actor=request.user,
                accepted_problems=accepted,
                confirmed_kinds=registry.confirmed_from_post(request.POST),
            )
        except ScheduleChangeError as exc:
            return self.render_page(
                errors=exc.errors,
                status=409 if exc.stale else 400,
                confirmation=exc,
                confirm_match_id=match.pk,
            )
        except ValueError as exc:
            return self.render_page(errors=[str(exc)], status=400)
        for ref in unavailable:
            messages.warning(
                request, _("Referee %(referee)s is not available at this time.") % {"referee": ref}
            )
        messages.success(
            request,
            _("%(match)s scheduled, dangerously close to another match for the teams named.")
            % {"match": match.code},
        )
        return redirect(rest_clashes_url(self.stage))
