"""The element library pages: the site library (site admins) and a stage's own types, the Element
types tab of its map builder (anyone who may configure the league).

Both lists, both type forms and their actions share this module; the site library has no stage in
the URL and is not audited, a stage's types are (they are tournament data)."""

from __future__ import annotations

import json
from collections import Counter

from django.contrib import messages
from django.db import IntegrityError
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import TemplateView

from core.mixins import (
    CapabilityRequiredMixin,
    SiteAdminRequiredMixin,
    StageScopedMixin,
    TournamentLockedPostMixin,
)
from core.roles import Cap
from core.web.library_copy import update_plan_text
from core.web.saved_filters import (
    FilterSpec,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from rescue.elements import copies, icons, library
from rescue.elements.forms import PLACEMENT_LABELS, ElementTypeForm
from rescue.elements.schema import BUILTIN_TYPES, EFFECTS, ROLES
from rescue.maps.tile_library import stage_tiles
from rescue.models import RescueElementType, RescueMap
from rescue.views.guards import _is_maze_stage, _require_map_stage, _require_rescue_stage

SITE_KEY = "rescue_elements_site"
# The Group filter's value for "No group": the bar's empty field means nothing is picked.
NO_GROUP = "__none__"
LEAGUES = dict(RescueElementType.League.choices)


def _known(labels: dict[str, str], name: str) -> str:
    """The translated label of an effect or role; one this site does not know by its name."""
    label = labels.get(name)
    return _(label) if label else name


def _summary(row_or_doc, names: dict[str, str]) -> dict:
    """What a list row shows of a type document."""
    doc = getattr(row_or_doc, "document", row_or_doc)
    icon = doc.get("icon")
    link = doc.get("link")
    return {
        "doc": doc,
        "icon_html": icons.img(icon) if icon and icon["kind"] != "text" else "",
        "icon_text": icon["value"] if icon and icon["kind"] == "text" else "",
        "placement": PLACEMENT_LABELS.get(doc["placement"], doc["placement"]),
        "link": (
            names.get(link["input"], link["input"])
            + "".join(f", {k} = {v}" for k, v in link["values"].items())
            if link
            else ""
        ),
        "effects": [
            *([_known(ROLES, doc["role"])] if doc.get("role") else []),
            *(_known(EFFECTS, n) for n, on in doc["effects"].items() if on),
        ],
        "fields": len(doc["fields"]),
    }


def _row(row, names) -> dict:
    return {"row": row, **_summary(row, names)}


def _builtin(names) -> list[dict]:
    return [_summary(doc, names) for doc in BUILTIN_TYPES.values()]


def _filtered(request, tournament, key, rows, *, with_league, extra_groups=()):
    """``rows`` narrowed by the saved filter bar (group and, on the site page, league).
    ``extra_groups``: groups to offer that no row is in yet. ``picked_groups`` is the groups picked
    (``None``: no group filter)."""
    names = sorted({*(r.group for r in rows), *extra_groups})
    groups = {g or NO_GROUP: g or _("No group") for g in names}
    fields = {"group": multi_cleaner(set(groups))}
    multi = {"group"}
    if with_league:
        fields["league"] = multi_cleaner(set(LEAGUES))
        multi.add("league")
    spec = FilterSpec(key=key, fields=fields, multi=frozenset(multi))
    state = resolve_filters(request, tournament, spec)
    shown = list(rows)
    picked = None
    if "group" in state.values:
        picked = ["" if g == NO_GROUP else g for g in state.values["group"]]
        shown = [r for r in shown if r.group in picked]
    if "league" in state.values:
        shown = [r for r in shown if r.league in state.values["league"]]
    choices = [("group", _("Group"), groups)] + (
        [("league", _("League"), LEAGUES)] if with_league else []
    )
    bar = filter_bar_context(
        spec,
        state,
        shown=len(shown),
        total=len(rows),
        noun="type",
        choices=tuple(choices),
        league_field=None,  # the league values are strings; the chip comes from choices
    )
    return shown, {
        **bar,
        "group_choices": list(groups.items()),
        "league_choices": list(LEAGUES.items()),
        "with_league": with_league,
        "picked_groups": picked,
    }


class TypeEditMixin:
    """The type form page, for a new type or a stored one. A view says which row (``type_row``) and
    where to go back to (``back_url``)."""

    template_name = "rescue/element_type_edit.html"

    def type_row(self) -> RescueElementType:
        raise NotImplementedError

    def back_url(self) -> str:
        raise NotImplementedError

    def can_delete(self) -> bool:
        return self.type_row().pk is not None

    def type_context(self, form=None):
        row = self.type_row()
        form = form or ElementTypeForm(row)
        return {
            "form": form,
            "row": row,
            "league_label": LEAGUES[row.league],
            "back_url": self.back_url(),
            "can_delete": self.can_delete(),
            "icon_buttons": [
                (value, label, self._icon_preview(form, value), self._icon_data(form, value))
                for value, label in form.fields["icon"].choices
            ],
            "link_groups": [
                {**g, "fields": [form[name] for name in g["fields"]]} for g in form.link_groups
            ],
        }

    @staticmethod
    def _icon_preview(form, value):
        """What a button of the icon choice shows: the built-in drawing, or the stored custom icon."""
        if value == "keep":
            return icons.img(form.doc["icon"], "#374151")
        return mark_safe(icons.ICONS.get(value, ""))

    @staticmethod
    def _icon_data(form, value):
        """The icon a choice stands for as JSON ``{kind, value}`` (the browser draws the thumbnail and
        the preview from it), or "" for a choice that is no icon."""
        icon = form.doc.get("icon") if value == "keep" else None
        if value in icons.ICONS:
            icon = {"kind": "svg", "value": icons.ICONS[value]}
        return json.dumps(icon) if icon else ""

    def type_post(self, request):
        row = self.type_row()
        if request.POST.get("action") == "delete":
            if row.pk is None:
                raise Http404
            name = row.name
            row.delete()
            messages.success(
                request, _("Deleted %(name)s. Maps keep the types they embed.") % {"name": name}
            )
            return redirect(self.back_url())
        form = ElementTypeForm(row, request.POST, request.FILES)
        if form.is_valid():
            try:
                form.save()
            except IntegrityError:
                pass
            else:
                messages.success(request, _("Saved %(name)s.") % {"name": form.row.name})
                return redirect(self.back_url())
        return self.render_to_response(self.get_context_data(form=form), status=400)


# --- the site library ---------------------------------------------------------------------------


class LibraryView(SiteAdminRequiredMixin, TemplateView):
    template_name = "rescue/element_types.html"

    def get_context_data(self, **kwargs):
        rows = list(library.site_rows())
        shown, bar = _filtered(self.request, None, SITE_KEY, rows, with_league=True)
        names = {lg: {c["id"]: c["name"] for c in library.link_choices(lg)} for lg in LEAGUES}
        return super().get_context_data(
            **kwargs,
            scope=None,
            base_template="documents/_site_frame.html",
            entries=[_row(r, names[r.league]) for r in shown],
            builtin=_builtin({}),
            new_links=[
                (league, reverse("rescue_elements:library_new", kwargs={"league": league}))
                for league in LEAGUES
            ],
            league_names=LEAGUES,
            **bar,
        )

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") != "load":
            return HttpResponseBadRequest("Unknown action.")  # not translated
        written = library.load_bundled()
        messages.success(
            request,
            _("Loaded the bundled types (%(count)s added or restored).") % {"count": written},
        )
        return redirect("rescue_elements:library")


class LibraryEditView(SiteAdminRequiredMixin, TypeEditMixin, TemplateView):
    def type_row(self):
        if not hasattr(self, "_row_cache"):
            if "pk" in self.kwargs:
                self._row_cache = get_object_or_404(library.site_rows(), pk=self.kwargs["pk"])
            elif self.kwargs.get("league") in LEAGUES:
                self._row_cache = RescueElementType(league=self.kwargs["league"])
            else:
                raise Http404
        return self._row_cache

    def back_url(self):
        return reverse("rescue_elements:library")

    def get_context_data(self, **kwargs):
        form = kwargs.pop("form", None)
        return super().get_context_data(
            **kwargs, base_template="documents/_site_frame.html", **self.type_context(form)
        )

    def post(self, request, *args, **kwargs):
        return self.type_post(request)


# --- a stage's types: the Element types tab of its map builder ----------------------------------


def _picked(groups) -> str:
    return ", ".join(g or _("no group") for g in groups) if groups else _("every group")


class StageElementMixin(TournamentLockedPostMixin, CapabilityRequiredMixin, StageScopedMixin):
    """The Element types tab of a map builder: the types are the stage's own, for its league."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def _stage(self):
        return _require_map_stage(_require_rescue_stage(self.stage))

    def _map(self):
        if not hasattr(self, "_map_cache"):
            self._map_cache = get_object_or_404(
                RescueMap, pk=self.kwargs["map_pk"], stage=self._stage()
            )
        return self._map_cache

    def page_url(self, name="rescue:stage_map_element_types", **extra):
        stage = self._stage()
        kwargs = {
            "slug": self.tournament.slug,
            "abbrev": stage.league.abbrev,
            "pk": stage.pk,
            "map_pk": self._map().pk,
        }
        return reverse(name, kwargs={**kwargs, **extra})

    def frame(self) -> dict:
        stage, map_row = self._stage(), self._map()
        return {
            "tournament": self.tournament,
            "league": stage.league,
            "stage": stage,
            "map": map_row,
            "builder_title": f"{map_row.name} · "
            + (_("Maze map builder") if _is_maze_stage(stage) else _("Line map builder")),
            "builder_tabs": stage_tiles.builder_tabs(stage, map_row, "types"),
            "maps_url": reverse(
                "rescue:stage_maps",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": stage.league.abbrev,
                    "pk": stage.pk,
                },
            ),
            "builder_url": self.page_url("rescue:stage_map_editor"),
            "base_template": "tournament/_base_tournament.html",
        }


class StageElementTypesView(StageElementMixin, TemplateView):
    """The stage's types, the library to copy from, the built-in types."""

    template_name = "rescue/element_types.html"

    def get_context_data(self, **kwargs):
        stage = self._stage()
        league = stage.stage_type
        rows = list(copies.rows(stage))
        site = copies.site_groups(league)
        shown, bar = _filtered(
            self.request,
            self.tournament,
            f"rescue_stage_elements_{stage.pk}",
            rows,
            with_league=False,
            extra_groups=[g["group"] for g in site],
        )
        names = {c["id"]: c["name"] for c in library.link_choices(league, self.tournament)}
        full = copies.plan(stage)  # every group, once: the counts, the row pills and the sentence
        newer = {r.pk: r for r in [*full.refresh, *full.kept]}
        missing = Counter(r.group for r in full.add)
        newer_in = Counter(r.source.group for r in newer.values())
        kept_in = Counter(r.source.group for r in full.kept)
        picked = bar["picked_groups"]
        plan = full.only(picked)
        return super().get_context_data(
            **kwargs,
            **self.frame(),
            scope=stage,
            archived=self.tournament.is_archived,
            entries=[
                {
                    **_row(r, names),
                    "edit_url": self.page_url("rescue:stage_map_element_type_edit", element=r.pk),
                    "changed": copies.changed_here(r),
                    "newer": r.pk in newer,
                }
                for r in shown
            ],
            builtin=_builtin(names),
            site_groups=[
                {
                    "group": g["group"],
                    "count": len(g["rows"]),
                    "missing": missing[g["group"]],
                    "newer": newer_in[g["group"]],
                    "changed": kept_in[g["group"]],
                }
                for g in site
            ],
            plan=plan,
            plan_text=update_plan_text(plan.add, plan.refresh, plan.kept, "type", _picked(picked)),
            new_url=self.page_url("rescue:stage_map_element_type_new"),
            league_label=LEAGUES[league],
            is_site_admin=self.request.user.is_superuser,
            **bar,
        )

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        back = redirect(self.page_url())
        action = request.POST.get("action")
        if action == "copy_group":
            group = request.POST.get("group", "")
            made = copies.copy_group(stage, group)
            if made:
                messages.success(
                    request,
                    ngettext(
                        "Copied %(count)s type of %(group)s.",
                        "Copied %(count)s types of %(group)s.",
                        len(made),
                    )
                    % {"count": len(made), "group": group or _("no group")},
                )
            else:
                messages.info(request, _("This stage has every type of that group already."))
            return back
        if action == "sync":
            groups = request.POST.getlist("group") or None
            found = copies.plan(stage, groups)
            if not found:
                messages.info(
                    request,
                    update_plan_text(found.add, found.refresh, found.kept, "type", _picked(groups)),
                )
                return back
            text = copies.apply(stage, actor=request.user, found=found)
            messages.success(
                request,
                _("Updated this stage from the site library: %(changes)s Maps were not changed.")
                % {"changes": text},
            )
            return back
        if action not in ("update", "copy", "delete"):
            return HttpResponseBadRequest("Unknown action.")  # not translated
        pk = request.POST.get("type", "")
        row = get_object_or_404(copies.rows(stage), pk=int(pk) if pk.isdigit() else 0)
        if action == "update":
            if row.source is None:
                raise Http404
            copies.update_from_library(row)
            messages.success(
                request,
                _("%(name)s now has the library's type. Maps were not changed.")
                % {"name": row.name},
            )
        elif action == "copy":
            messages.success(
                request, _("Copied as %(name)s.") % {"name": copies.duplicate(row).name}
            )
        elif action == "delete":
            row.delete()
            messages.success(
                request,
                _("Deleted %(name)s. Maps keep the types they embed.") % {"name": row.name},
            )
        return back


class StageElementTypeEditView(StageElementMixin, TypeEditMixin, TemplateView):
    """A type of this stage, or a new type of the stage's league."""

    def type_row(self):
        if not hasattr(self, "_row_cache"):
            stage = self._stage()
            if "element" in self.kwargs:
                self._row_cache = get_object_or_404(copies.rows(stage), pk=self.kwargs["element"])
            else:
                self._row_cache = RescueElementType(stage=stage, league=stage.stage_type)
        return self._row_cache

    def back_url(self):
        return self.page_url()

    def get_context_data(self, **kwargs):
        form = kwargs.pop("form", None)
        return super().get_context_data(**kwargs, **self.frame(), **self.type_context(form))

    def locked_post(self, request, *args, **kwargs):
        self._map()  # a map of another stage is a 404 before anything is written
        return self.type_post(request)
