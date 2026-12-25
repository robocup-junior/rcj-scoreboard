"""The element library pages: the site library (site admins) and a stage's own types, the Element
types tab of its map builder (anyone who may configure the league).

Both lists, both type forms and their actions share this module; the site library has no stage in
the URL and is not audited, a stage's types are (they are tournament data)."""

from __future__ import annotations

import json
from collections import Counter

from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin, SiteAdminRequiredMixin
from core.roles import Cap
from core.web.library_views import LibraryCopyView
from core.web.post_actions import PostActions
from core.web.saved_filters import (
    FilterSpec,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from rescue.elements import icons, library
from rescue.elements.forms import PLACEMENT_LABELS, ElementTypeForm
from rescue.elements.library import LIBRARY
from rescue.elements.schema import BUILTIN_TYPES, EFFECTS, ROLES
from rescue.maps.tile_library import stage_tiles
from rescue.models import RescueElementType
from rescue.views.base import RescueMapPage

SITE_KEY = "rescue_elements_site"
# The Group filter's value for "No group": the bar's empty field means nothing is picked.
NO_GROUP = "__none__"
LEAGUES = dict(RescueElementType.League.choices)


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
            *([ROLES.get(doc["role"], doc["role"])] if doc.get("role") else []),
            *(EFFECTS.get(n, n) for n, on in doc["effects"].items() if on),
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
    groups = {g or NO_GROUP: g or "No group" for g in names}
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
    choices = [("group", "Group", groups)] + (
        [("league", "League", LEAGUES)] if with_league else []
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
            messages.success(request, f"Deleted {name}. Maps keep the types they embed.")
            return redirect(self.back_url())
        form = ElementTypeForm(row, request.POST, request.FILES)
        if form.is_valid():
            form.save()
            messages.success(request, f"Saved {form.row.name}.")
            return redirect(self.back_url())
        return self.render_to_response(self.get_context_data(form=form), status=form.invalid_status)


# --- the site library ---------------------------------------------------------------------------


class LibraryView(SiteAdminRequiredMixin, PostActions, TemplateView):
    template_name = "rescue/element_types.html"

    def get_context_data(self, **kwargs):
        rows = list(LIBRARY.rows())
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
            **bar,
        )

    def do_load(self, request):
        written = LIBRARY.load_bundled()
        messages.success(request, f"Loaded the bundled types ({written} added or restored).")
        return redirect("rescue_elements:library")


class LibraryEditView(SiteAdminRequiredMixin, TypeEditMixin, TemplateView):
    def type_row(self):
        if not hasattr(self, "_row_cache"):
            if "pk" in self.kwargs:
                self._row_cache = get_object_or_404(LIBRARY.rows(), pk=self.kwargs["pk"])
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

    @transaction.atomic
    def post(self, request, *args, **kwargs):
        return self.type_post(request)


class LibraryCopyTypeView(LibraryCopyView):
    library = LIBRARY
    edit_route = "rescue_elements:library_edit"


# --- a stage's types: the Element types tab of its map builder ----------------------------------


def _picked(groups) -> str:
    return ", ".join(g or "no group" for g in groups) if groups else "every group"


def _in_groups(rows, groups) -> list:
    return [row for row in rows if row.group in groups]


class StageElementMixin(TournamentLockedPostMixin, CapabilityRequiredMixin, RescueMapPage):
    """The Element types tab of a map builder: the types are the stage's own, for its league."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def page_url(self, name="rescue:stage_map_element_types", **extra):
        return self.map_url(name, **extra)

    def frame(self) -> dict:
        return {
            "map": self.map_row,
            "builder_title": stage_tiles.builder_title(self.stage, self.map_row),
            "builder_tabs": stage_tiles.builder_tabs(self.stage, self.map_row, "types"),
            "maps_url": self.url("rescue:stage_maps"),
            "builder_url": self.map_url("rescue:stage_map_editor"),
            "base_template": "tournament/_base_tournament.html",
        }


class StageElementTypesView(StageElementMixin, PostActions, TemplateView):
    """The stage's types, the library to copy from, the built-in types."""

    template_name = "rescue/element_types.html"

    def get_context_data(self, **kwargs):
        stage = self.stage
        league = stage.stage_type
        rows = list(LIBRARY.rows(stage))
        site = list(LIBRARY.rows().filter(league=league))
        shown, bar = _filtered(
            self.request,
            self.tournament,
            f"rescue_stage_elements_{stage.pk}",
            rows,
            with_league=False,
            extra_groups=[r.group for r in site],
        )
        names = {c["id"]: c["name"] for c in library.link_choices(league, self.tournament)}
        full = LIBRARY.plan(stage, site)  # every group: the counts and the row pills
        newer = {r.pk: r for r in [*full.refresh, *full.kept]}
        missing = Counter(r.group for r in full.add)
        newer_in = Counter(r.source.group for r in newer.values())
        kept_in = Counter(r.source.group for r in full.kept)
        picked = bar["picked_groups"]
        plan = full if picked is None else LIBRARY.plan(stage, _in_groups(site, picked))
        return super().get_context_data(
            **kwargs,
            **self.frame(),
            scope=stage,
            archived=self.tournament.is_archived,
            entries=[
                {
                    **_row(r, names),
                    "edit_url": self.page_url("rescue:stage_map_element_type_edit", element=r.pk),
                    "changed": LIBRARY.changed(r),
                    "newer": r.pk in newer,
                }
                for r in shown
            ],
            builtin=_builtin(names),
            site_groups=[
                {
                    "group": group,
                    "count": count,
                    "missing": missing[group],
                    "newer": newer_in[group],
                    "changed": kept_in[group],
                }
                for group, count in Counter(r.group for r in site).items()
            ],
            plan=plan,
            plan_text=plan.text(_picked(picked)),
            new_url=self.page_url("rescue:stage_map_element_type_new"),
            league_label=LEAGUES[league],
            is_site_admin=self.request.user.is_superuser,
            **bar,
        )

    def action_args(self, request):
        return (redirect(self.page_url()),)  # first: a map of another stage is a 404

    def _site(self):
        """The site library's types of the stage's league."""
        return LIBRARY.rows().filter(league=self.stage.stage_type)

    def _own(self, request) -> RescueElementType:
        """The posted type of the stage."""
        return get_object_or_404(LIBRARY.rows(self.stage), pk=parse_pk(request.POST.get("type")))

    def do_copy_group(self, request, back):
        group = request.POST.get("group", "")
        missing = LIBRARY.plan(self.stage, _in_groups(self._site(), [group])).add
        made = [LIBRARY.copy(row, self.stage) for row in missing]
        if made:
            messages.success(
                request,
                f"Copied {len(made)} type{'s' if len(made) != 1 else ''} of {group or 'no group'}.",
            )
        else:
            messages.info(request, "This stage has every type of that group already.")
        return back

    def do_sync(self, request, back):
        groups, site = request.POST.getlist("group"), self._site()
        plan = LIBRARY.plan(self.stage, _in_groups(site, groups) if groups else site)
        if plan:
            text = LIBRARY.apply(self.stage, plan)
            messages.success(
                request, f"Updated this stage from the site library: {text} Maps were not changed."
            )
        else:
            messages.info(request, plan.text(_picked(groups)))
        return back

    def do_update(self, request, back):
        row = self._own(request)
        if row.source is None:
            raise Http404
        LIBRARY.update(row)
        messages.success(request, f"{row.name} now has the library's type. Maps were not changed.")
        return back

    def do_copy(self, request, back):
        copy = LIBRARY.copy(self._own(request), self.stage, source=None)
        messages.success(request, f"Copied as {copy.name}.")
        return back

    def do_delete(self, request, back):
        row = self._own(request)
        row.delete()
        messages.success(request, f"Deleted {row.name}. Maps keep the types they embed.")
        return back


class StageElementTypeEditView(StageElementMixin, TypeEditMixin, TemplateView):
    """A type of this stage, or a new type of the stage's league."""

    def type_row(self):
        if not hasattr(self, "_row_cache"):
            stage = self.stage
            if "element" in self.kwargs:
                self._row_cache = get_object_or_404(LIBRARY.rows(stage), pk=self.kwargs["element"])
            else:
                self._row_cache = RescueElementType(stage=stage, league=stage.stage_type)
        return self._row_cache

    def back_url(self):
        return self.page_url()

    def get_context_data(self, **kwargs):
        form = kwargs.pop("form", None)
        return super().get_context_data(**kwargs, **self.frame(), **self.type_context(form))

    def locked_post(self, request, *args, **kwargs):
        self.map_row  # noqa: B018 - a map of another stage is a 404 before anything is written
        return self.type_post(request)
