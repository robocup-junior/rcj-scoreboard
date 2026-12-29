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
from rescue.maps import model as map_model
from rescue.maps.elements import LINE, MAZE
from rescue.models import RescueMap, RescueRun
from rescue.rules.layout.check import MUST
from rescue.views.guards import _is_maze_stage, _require_map_stage, _require_rescue_stage
from rescue.views.map_elements import check_environment, map_cards


def tiles(doc: dict) -> list[str]:
    """Every tile the check covers, floor by floor."""
    if doc["league"] == "line":
        return [map_model.key(t["x"], t["y"], t["z"]) for t in doc["tiles"]]
    width, length, floors = map_model.size(doc)
    holes = {tuple(h) for h in doc["holes"]}
    return [
        map_model.key(x, y, z)
        for z in range(floors)
        for y in range(length)
        for x in range(width)
        if (x, y) not in holes
    ]


def ticked(check: dict, doc: dict) -> dict[str, dict]:
    return {key: check[key] for key in tiles(doc) if key in check}


def is_complete(check: dict, doc: dict) -> bool:
    all_tiles = tiles(doc)
    return bool(all_tiles) and all(key in check for key in all_tiles)


def apply(check: dict, doc: dict, keys: list[str], on: bool, by: dict, at: str) -> dict:
    known = set(tiles(doc))
    if not keys or not all(isinstance(k, str) and k in known for k in keys):
        raise ValueError("Not a tile of this map.")
    out = {k: v for k, v in check.items() if k in known}
    for key in keys:
        if not on:
            out.pop(key, None)
        else:
            out.setdefault(key, {"by": by, "at": at})
    return out


def _must_fix(stage, document):
    cards = map_cards(stage, document, MAZE if _is_maze_stage(stage) else LINE)
    return [p for p in cards["problems"] if p.level == MUST]


def _state(course, document) -> dict:
    return {
        "ticks": ticked(course.course_check, document),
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
                "tiles": tiles(document),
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
            course.course_check = apply(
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
            if not is_complete(course.course_check, document):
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
