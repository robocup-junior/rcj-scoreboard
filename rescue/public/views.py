"""The public map builders under ``/service/``: anyone, no login, no tournament, no rule set.

The map lives in the visitor's browser (a draft in ``localStorage``, an exported file). The
server keeps nothing: the pages are the tournament builders' body with the site library's types, and
the four POST routes only answer for the document they are given (the checks card, a picture, the
cognitive-target PDF, a file check) and store nothing.
"""

from __future__ import annotations

import io

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.utils.decorators import method_decorator
from django.utils.http import content_disposition_header
from django.utils.translation import gettext as _
from django.views.generic import TemplateView, View
from django_ratelimit.decorators import ratelimit

from core.ratelimit import client_ip
from rescue.elements.schema import effects_for, roles_for
from rescue.forms import RescueMapEditorForm, RescueMazeMapEditorForm
from rescue.map_render import render_line_map_png, render_maze_map_png
from rescue.maps import format as map_format
from rescue.maps import line_zone, targets_pdf
from rescue.maps import model as map_model
from rescue.maps.elements import MAZE
from rescue.maps.targets_pdf import targets_of
from rescue.views.map_elements import public_builder_context, public_cards

#: The largest document a POST here is read from, in characters (a 100 by 100 map is well under it).
MAX_BODY = 1_000_000
#: A picture is drawn in memory: at most this many tiles on the floor.
MAX_PICTURE_TILES = 2_500
EREBUS_URL = "https://world.erebus.rcj.cloud/"
RENDER_LIMIT = method_decorator(ratelimit(key=client_ip, rate="30/m", method="POST", block=False))
#: The checks run on every change in the builder, so their limit is far higher than a picture's; it
#: keeps one address from asking for them without end (a map is already capped by ``format``).
CHECK_LIMIT_PER_MIN = 240
CHECK_RATE = f"{CHECK_LIMIT_PER_MIN}/m"
CHECK_LIMIT = method_decorator(
    ratelimit(key=client_ip, rate=CHECK_RATE, method="POST", block=False)
)


class HomeView(TemplateView):
    template_name = "rescue/public/service_home.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(erebus_url=EREBUS_URL, **kwargs)


class BuilderView(TemplateView):
    """The Line or Maze builder (``kind``) on a blank map."""

    template_name = "rescue/public/builder.html"
    kind = ""

    def get_context_data(self, **kwargs):
        builder = public_builder_context(self.kind)
        form_class = RescueMazeMapEditorForm if self.kind == MAZE else RescueMapEditorForm
        initial = {
            "name": builder["map_document"]["name"],
            "league_type": builder["map_document"]["league_type"],
        }
        return super().get_context_data(
            **builder,
            public=True,
            form=form_class(initial=initial),
            type_effects=effects_for(self.kind),
            type_roles=roles_for(self.kind),
            **kwargs,
        )


class _DocumentPost(View):
    """A POST that is given a map document (``definition_json``) and answers for it; nothing is
    stored. A body over :data:`MAX_BODY` is refused (413), a document that is no map 400 with the
    first problem as the answer's text."""

    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        raw = request.POST.get("definition_json") or ""
        if (
            len(raw) > MAX_BODY
        ):  # the CSRF check has read the body: Django's own cap (2.5 MB) bounded it
            return self.refuse(_("This map is too large."), 413)
        try:
            document = map_format.load_text(raw)
        except map_format.MapFormatError as error:
            return self.refuse(str(error), 400)
        with line_zone.remembered():  # the checks ask for the zone several times
            return self.answer(request, document)

    def refuse(self, text, status):
        return HttpResponse(text, status=status)

    def answer(self, request, document):
        raise NotImplementedError


class _CheckedPost(_DocumentPost):
    """A post that costs work but is no picture: answered at :data:`CHECK_RATE` an address."""

    @CHECK_LIMIT
    def post(self, request, *args, **kwargs):
        if getattr(request, "limited", False):
            return self.refuse(_("Too many checks just now; try again in a minute."), 429)
        return super().post(request, *args, **kwargs)


class CardsView(_CheckedPost):
    """The checks card of the map on screen (what the builder's Checks panel shows)."""

    def answer(self, request, document):
        return render(request, "rescue/_map_elements_cards.html", {"cards": public_cards(document)})


class CheckView(_CheckedPost):
    """An imported file: ``{"ok": true, "document": ...}`` (the map as the builder opens it) or
    ``{"ok": false, "error": <the first problem>}``, always a 200: a file that is no map is an answer."""

    def refuse(self, text, status):
        return JsonResponse({"ok": False, "error": text})

    def answer(self, request, document):
        return JsonResponse({"ok": True, "document": map_model.with_routes(document)})


def _attachment(content: bytes, content_type: str, name: str) -> HttpResponse:
    response = HttpResponse(content, content_type=content_type)
    disposition = content_disposition_header(as_attachment=True, filename=name)
    response["Content-Disposition"] = disposition
    return response


class PngView(_DocumentPost):
    """One floor (``floor``, from 0) of the map as a PNG."""

    @RENDER_LIMIT
    def post(self, request, *args, **kwargs):
        if getattr(request, "limited", False):
            return self.refuse(_("Too many pictures just now; try again in a minute."), 429)
        return super().post(request, *args, **kwargs)

    def answer(self, request, document):
        size = document["size"]
        try:
            floor = int(request.POST.get("floor", 0))
        except ValueError:
            return self.refuse(_("That is not a floor."), 400)
        if not 0 <= floor < size["floors"]:
            return self.refuse(_("This map has no such floor."), 400)
        if size["width"] * size["length"] > MAX_PICTURE_TILES:
            return self.refuse(_("This map is too large for a picture."), 413)
        draw = render_maze_map_png if document["league"] == MAZE else render_line_map_png
        buffer = io.BytesIO()
        draw(document, floor=floor).save(buffer, format="PNG")
        return _attachment(
            buffer.getvalue(), "image/png", f"{document['name'] or 'map'}-floor-{floor + 1}.png"
        )


class TargetsPdfView(_DocumentPost):
    """The cognitive targets of a map, printed at size, each with its state."""

    @RENDER_LIMIT
    def post(self, request, *args, **kwargs):
        if getattr(request, "limited", False):
            return self.refuse(_("Too many pages just now; try again in a minute."), 429)
        return super().post(request, *args, **kwargs)

    def answer(self, request, document):
        return _attachment(
            targets_pdf.render(targets_of(document)),
            "application/pdf",
            f"{document['name'] or 'map'}-cognitive-targets.pdf",
        )
