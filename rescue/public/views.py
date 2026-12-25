"""The public map builders under ``/service/``: anyone, no login, no tournament, no rule set.

The map lives in the visitor's browser (a draft in ``localStorage``, an exported file). The
server keeps nothing: the pages are the tournament builders' body with the site library's types, and
the four POST routes only answer for the document they are given (the checks card, a picture, the
cognitive-target PDF, a file check) and store nothing.
"""

from __future__ import annotations

from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.generic import TemplateView, View
from django_ratelimit.core import is_ratelimited

from core.ratelimit import client_ip
from core.web.responses import attachment
from rescue.elements.schema import effects_for, roles_for
from rescue.forms import MAP_EDITOR_FORMS
from rescue.map_render import floor_png
from rescue.maps import format as map_format
from rescue.maps import line_zone, targets_pdf
from rescue.views.map_elements import map_cards, public_builder_context, with_routes
from rescue.views.map_targets import targets_of

#: The largest document a POST here is read from, in characters (a 100 by 100 map is well under it).
MAX_BODY = 1_000_000
#: A picture is drawn in memory: at most this many tiles on the floor.
MAX_PICTURE_TILES = 2_500
EREBUS_URL = "https://world.erebus.rcj.cloud/"
#: Posts a minute one address may make. The checks run on every change in the builder, so their
#: limit is far higher than a picture's (a map is already capped by ``format``).
RENDER_LIMIT_PER_MIN = 30
CHECK_LIMIT_PER_MIN = 240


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
        initial = {
            "name": builder["map_document"]["name"],
            "league_type": builder["map_document"]["league_type"],
        }
        return super().get_context_data(
            **builder,
            public=True,
            form=MAP_EDITOR_FORMS[self.kind](initial=initial),
            type_effects=effects_for(self.kind),
            type_roles=roles_for(self.kind),
            **kwargs,
        )


class _DocumentPost(View):
    """A POST that is given a map document (``definition_json``) and answers for it; nothing is
    stored. An address may post ``limit`` times a minute, counted by ``limit_group`` (429). A body
    over :data:`MAX_BODY` is refused (413), a document that is no map 400 with the first problem as
    the answer's text."""

    http_method_names = ["post"]
    limit = CHECK_LIMIT_PER_MIN
    limit_group = "rescue-public-checks"
    limited_noun = "checks"

    def post(self, request, *args, **kwargs):
        if is_ratelimited(
            request, group=self.limit_group, key=client_ip, rate=f"{self.limit}/m", increment=True
        ):
            return self.refuse(
                f"Too many {self.limited_noun} just now; try again in a minute.", 429
            )
        raw = request.POST.get("definition_json") or ""
        # the CSRF check has read the body: Django's own cap (2.5 MB) bounded it
        if len(raw) > MAX_BODY:
            return self.refuse("This map is too large.", 413)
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


class CardsView(_DocumentPost):
    """The checks card of the map on screen (what the builder's Checks panel shows)."""

    def answer(self, request, document):
        cards = map_cards(None, document)
        return render(request, "rescue/_map_elements_cards.html", {"cards": cards})


class CheckView(_DocumentPost):
    """An imported file: ``{"ok": true, "document": ...}`` (the map as the builder opens it) or
    ``{"ok": false, "error": <the first problem>}``, always a 200: a file that is no map is an answer."""

    def refuse(self, text, status):
        return JsonResponse({"ok": False, "error": text})

    def answer(self, request, document):
        return JsonResponse({"ok": True, "document": with_routes(document)})


class PngView(_DocumentPost):
    """One floor (``floor``, from 0) of the map as a PNG."""

    limit = RENDER_LIMIT_PER_MIN
    limit_group = "rescue-public-png"
    limited_noun = "pictures"

    def answer(self, request, document):
        size = document["size"]
        try:
            floor = int(request.POST.get("floor", 0))
        except ValueError:
            return self.refuse("That is not a floor.", 400)
        if not 0 <= floor < size["floors"]:
            return self.refuse("This map has no such floor.", 400)
        if size["width"] * size["length"] > MAX_PICTURE_TILES:
            return self.refuse("This map is too large for a picture.", 413)
        name = document["name"] or "map"
        return attachment(floor_png(document, floor), "image/png", f"{name}-floor-{floor + 1}.png")


class TargetsPdfView(_DocumentPost):
    """The cognitive targets of a map, printed at size, each with its state."""

    limit = RENDER_LIMIT_PER_MIN
    limit_group = "rescue-public-targets"
    limited_noun = "pages"

    def answer(self, request, document):
        name = document["name"] or "map"
        return attachment(
            targets_pdf.render(targets_of(document)),
            "application/pdf",
            f"{name}-cognitive-targets.pdf",
        )
