"""The Check course page of a map (D95): a saved checklist of its tiles, and Mark ready."""

import json

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from rescue.maps import course_check
from rescue.maps import model as map_model
from rescue.maps.elements import LINE, MAZE
from rescue.models import RescueMap, RescueRun
from rescue.rules.layout.check import MUST
from rescue.views.guards import _is_maze_stage, _require_map_stage, _require_rescue_stage
from rescue.views.map_elements import check_environment, map_cards


def _must_fix(stage, document):
    cards = map_cards(stage, document, MAZE if _is_maze_stage(stage) else LINE)
    return [p for p in cards["problems"] if p.level == MUST]


def _state(course, document) -> dict:
    return {
        "ticks": course_check.ticked(course.course_check, document),
        "ready": course.is_finished,
    }


class RescueMapCheckView(CapabilityRequiredMixin, StageScopedMixin, TemplateView):
    """Show the saved course with its checklist, kept on the server for everyone checking it."""

    required_caps = Cap.LEAGUE_CONFIGURE
    template_name = "rescue/course_check.html"

    def get_context_data(self, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        course = get_object_or_404(RescueMap, stage=stage, pk=kwargs["map_pk"])
        document = map_model.load(course)
        route = {"slug": self.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk}
        must_fix = _must_fix(stage, document)
        return super().get_context_data(
            **kwargs,
            tournament=self.tournament,
            league=stage.league,
            stage=stage,
            map=course,
            maze=_is_maze_stage(stage),
            map_document=document,
            builder_environment=check_environment(document),
            check_state={
                **_state(course, document),
                "tiles": course_check.tiles(document),
                "mustFix": len(must_fix),
            },
            must_fix=must_fix,
            tick_url=self._url("rescue:stage_map_check_tick", route, course),
            ready_url=self._url("rescue:stage_map_ready", route, course),
            editor_url=self._url("rescue:stage_map_editor", route, course),
        )

    @staticmethod
    def _url(name, route, course):
        return reverse(name, kwargs={**route, "map_pk": course.pk})


class RescueMapCheckTickView(CapabilityRequiredMixin, StageScopedMixin, View):
    """JSON: ``GET`` the saved ticks, ``POST {"tiles": ["x,y,z"], "ticked": bool}`` to tick or untick
    tiles as the signed-in user. Both answer ``{"ticks": {...}, "ready": bool}``."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def _course(self, *, lock=False):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        rows = RescueMap.objects.select_for_update() if lock else RescueMap.objects
        return get_object_or_404(rows, stage=stage, pk=self.kwargs["map_pk"])

    def get(self, request, *args, **kwargs):
        course = self._course()
        return JsonResponse(_state(course, map_model.load(course)))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        course = self._course(lock=True)
        document = map_model.load(course)
        try:
            body = json.loads(request.body)
            user = request.user
            course.course_check = course_check.apply(
                course.course_check,
                document,
                body["tiles"],
                body["ticked"] is True,
                {"id": user.pk, "name": user.get_full_name().strip() or user.email},
                timezone.now().isoformat(),
            )
        except ValueError, KeyError, TypeError:
            return JsonResponse({"error": "Not a tick of this map."}, status=400)
        course.save(update_fields=["course_check"])  # only its own field: never a Draft reset
        return JsonResponse(_state(course, document))


class RescueMapReadyView(CapabilityRequiredMixin, StageScopedMixin, View):
    """``POST action=ready``: mark the map ready when every tile is ticked and no Must fix is left,
    checked again here. ``action=draft``: back to Draft, the ticks kept."""

    required_caps = Cap.LEAGUE_CONFIGURE

    @locks_tournament
    def post(self, request, *args, **kwargs):
        stage = _require_map_stage(_require_rescue_stage(self.stage))
        course = get_object_or_404(
            RescueMap.objects.select_for_update(), stage=stage, pk=kwargs["map_pk"]
        )
        if request.POST.get("action") == "draft":
            course.is_finished = False
        else:
            document = map_model.load(course)
            played = course.runs.filter(status__in=RescueRun.PLAYED_STATUSES).exists()
            if not played and map_model.outdated(document, stage):
                messages.error(
                    request,
                    "Open the map in the builder and save it first: its start or league type "
                    "is out of date.",
                )
                return self._back(kwargs, stage)
            if not course_check.is_complete(course.course_check, document):
                messages.error(request, "Tick every tile before marking the map ready.")
                return self._back(kwargs, stage)
            if _must_fix(stage, document):
                messages.error(request, "Fix what the checks list under Must fix first.")
                return self._back(kwargs, stage)
            course.is_finished = True
        course.save(update_fields=["is_finished"])
        return self._back(kwargs, stage)

    def _back(self, kwargs, stage):
        return redirect(
            "rescue:stage_map_check",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
            map_pk=kwargs["map_pk"],
        )
