"""The judge pages of a Line or Maze run (Start, Scoring, Review): shells that carry the run's
bundle (:func:`rescue.judge.bundle.for_run`); the drawing and the taps are the page's JavaScript.
Also what those pages fetch: the run's map as a PNG and the team's and robot's photos."""

from __future__ import annotations

import io

from django.contrib import messages
from django.http import FileResponse, Http404, HttpResponse, HttpResponseNotModified
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.views.generic import View

from core.roles import Cap
from inspection.models import Photo
from rescue.judge import bundle, flow
from rescue.judge.access import JudgeRunAccess
from rescue.judge.run_part import route
from rescue.map_render import render_line_map_png, render_maze_map_png
from rescue.maps import model as map_model
from rescue.models import RescueRun
from rescue.rules.service import NoRuleSet

#: The map picture is drawn at twice the size of the editors', so a tablet shows it sharp.
MAP_DETAIL = 2


class JudgePageView(JudgeRunAccess, View):
    """One page of the judge flow; ``page`` is ``start``, ``scoring`` or ``review``."""

    page: str
    template_name: str

    def get(self, request, *args, **kwargs):
        stage, run = self.judge_stage, self.run
        context = {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "run": run,
            "page": self.page,
        }
        if run.map_id is None:
            return render(
                request,
                "rescue/judge/notice.html",
                {
                    **context,
                    "notice": "no_map",
                    "can_assign_map": self.holds(Cap.SCHEDULE_EDIT),
                    "stage_has_maps": stage.rescue_maps.exists(),
                },
            )
        if self.page != "start" and run.status == RescueRun.Status.PENDING:
            return redirect(route(stage, run, "start"))  # not started, or reset by staff
        try:
            run, dropped = flow.drop_unfit(stage, run)
            data = bundle.for_run(stage, run, self.page, self.caps, get_token(request))
        except NoRuleSet:
            return render(request, "rescue/judge/notice.html", {**context, "notice": "no_rules"})
        if dropped:
            messages.warning(
                request,
                "The map or the rules of this run changed. Entries that no longer fit were "
                f"removed: {', '.join(dropped)}. Check them, and let the captain sign again.",
            )
        response = render(request, self.template_name, {**context, "bundle": data})
        # A tab restored from cache would run its clock late and hold an outdated status and draft.
        response["Cache-Control"] = "no-store"
        return response


class JudgeEntryView(JudgeRunAccess, View):
    """The address the Runs page and old links open (``.../judge/`` and ``.../judge-maze/``): on to
    the run's Start page."""

    def get(self, request, *args, **kwargs):
        stage = self.judge_stage
        return redirect(
            "rescue:stage_run_judge_start",
            slug=self.tournament.slug,
            abbrev=stage.league.abbrev,
            pk=stage.pk,
            run_pk=self.run.pk,
        )


class JudgeStartView(JudgePageView):
    page = "start"
    template_name = "rescue/judge/start.html"


class JudgeScoringView(JudgePageView):
    page = "scoring"
    template_name = "rescue/judge/scoring.html"


class JudgeReviewView(JudgePageView):
    page = "review"
    template_name = "rescue/judge/review.html"


class JudgeMapPngView(JudgeRunAccess, View):
    """The run's map, one floor (``?floor=0``, counted from 0), inline and cacheable until the map
    changes."""

    def get(self, request, *args, **kwargs):
        run = self.run
        if run.map_id is None:
            raise Http404
        try:
            floor = int(request.GET.get("floor", 0))
        except ValueError:
            raise Http404 from None
        tag = f'"{run.map_id}-{run.map.updated_at.timestamp()}-{floor}"'
        if request.headers.get("If-None-Match") == tag:
            return HttpResponseNotModified()
        document = map_model.load(run.map)
        if not 0 <= floor < document["size"]["floors"]:
            raise Http404("This map has no such floor.")
        draw = render_line_map_png if self.judge_stage.stage_type == "line" else render_maze_map_png
        buffer = io.BytesIO()
        draw(document, floor=floor, detail=MAP_DETAIL).save(buffer, format="PNG")
        response = HttpResponse(buffer.getvalue(), content_type="image/png")
        response["ETag"] = tag
        response["Cache-Control"] = "private, max-age=3600"
        return response


class JudgePhotoView(JudgeRunAccess, View):
    """The newest photo of the run's team or robot, as the thumbnail the Start page shows. The
    inspection photo route needs the right to inspect, which a judge does not hold."""

    of_robot = False

    def get(self, request, *args, **kwargs):
        run = self.run
        photos = Photo.objects.order_by("-created_at", "-pk")
        photo = (
            photos.filter(robot__team_id=run.team_id)
            if self.of_robot
            else photos.filter(team_id=run.team_id)
        ).first()
        if run.team_id is None or photo is None:
            raise Http404
        field = photo.thumbnail or photo.image
        try:
            response = FileResponse(field.open("rb"))
        except FileNotFoundError:
            raise Http404("The photo file is missing from storage.") from None
        response["Cache-Control"] = "private, max-age=3600"
        return response


class JudgeRobotPhotoView(JudgePhotoView):
    of_robot = True
