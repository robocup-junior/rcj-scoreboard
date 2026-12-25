"""The Check course page of a map: a saved checklist of its tiles, and Mark ready."""

import json

from django.contrib import messages
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.archive import locks_tournament
from core.mixins import CapabilityRequiredMixin
from core.roles import Cap
from rescue.constants import RESCUE_STAGE_TYPE_MAZE
from rescue.maps import course_check
from rescue.maps import model as map_model
from rescue.rules.layout.check import MUST
from rescue.views.base import RescueMapPage
from rescue.views.map_elements import map_cards


def _must_fix(stage, document):
    return [p for p in map_cards(stage, document)["problems"] if p.level == MUST]


def _state(course, document) -> dict:
    return {
        "ticks": course_check.ticked(course.course_check, document),
        "ready": course.is_finished,
    }


class RescueMapCheckView(CapabilityRequiredMixin, RescueMapPage, TemplateView):
    """Show the saved course with its checklist, kept on the server for everyone checking it."""

    required_caps = Cap.LEAGUE_CONFIGURE
    template_name = "rescue/course_check.html"

    def get_context_data(self, **kwargs):
        course = self.map_row
        document = map_model.load(course)
        must_fix = _must_fix(self.stage, document)
        return super().get_context_data(
            **kwargs,
            map=course,
            maze=self.stage.stage_type == RESCUE_STAGE_TYPE_MAZE,
            map_document=document,
            builder_environment={"league": document["league"]},
            check_state={
                **_state(course, document),
                "tiles": course_check.tiles(document),
                "mustFix": len(must_fix),
            },
            must_fix=must_fix,
            tick_url=self.map_url("rescue:stage_map_check_tick"),
            ready_url=self.map_url("rescue:stage_map_ready"),
            editor_url=self.map_url("rescue:stage_map_editor"),
        )


class RescueMapCheckTickView(CapabilityRequiredMixin, RescueMapPage, View):
    """JSON: ``GET`` the saved ticks, ``POST {"tiles": ["x,y,z"], "ticked": bool}`` to tick or untick
    tiles as the signed-in user. Both answer ``{"ticks": {...}, "ready": bool}``."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def get(self, request, *args, **kwargs):
        return JsonResponse(_state(self.map_row, map_model.load(self.map_row)))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        course = self.lock_map()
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


class RescueMapReadyView(CapabilityRequiredMixin, RescueMapPage, View):
    """``POST action=ready``: mark the map ready when every tile is ticked and no Must fix is left,
    checked again here. ``action=draft``: back to Draft, the ticks kept."""

    required_caps = Cap.LEAGUE_CONFIGURE

    @locks_tournament
    def post(self, request, *args, **kwargs):
        course = self.lock_map()
        back = redirect(self.map_url("rescue:stage_map_check"))
        ready = request.POST.get("action") != "draft"
        if ready:
            document = map_model.load(course)
            if not course_check.is_complete(course.course_check, document):
                messages.error(request, "Tick every tile before marking the map ready.")
                return back
            if _must_fix(self.stage, document):
                messages.error(request, "Fix what the checks list under Must fix first.")
                return back
        course.is_finished = ready
        course.save(update_fields=["is_finished"])
        return back
