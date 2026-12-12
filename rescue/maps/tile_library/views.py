"""The site Line tile library page (site admins): the designs, load the bundled ones, draw a new
one, edit the tags and attributes of one (and the strokes of a drawing), delete a drawing, copy one."""

import json
from functools import cached_property

from django import forms
from django.contrib import messages
from django.core.exceptions import ValidationError
from django.http import HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.safestring import mark_safe
from django.views.generic import FormView, TemplateView, View

from core.shorturl import SiteAdminRequiredMixin
from core.web.library_copy import LibraryCopyView
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from core.web.widgets import PickList
from rescue.maps.tile_library import connections, drawing, library, sets
from rescue.models import RescueTileDesign
from rescue.rules.models import RescueRuleSet

SPEC_KEY = "rescue_tiles_site"
KINDS = dict(RescueTileDesign.Kind.choices)
MAX_COUNT = 99  # a tile holds a handful of gaps or bumps; the cap keeps a typo from a huge number
IMAGE_URL = "images/rescue/line/tiles/"


def preview_svg(design: RescueTileDesign):
    """The drawing of a drawing design as inline SVG (numbers only, checked on the way in)."""
    return mark_safe(drawing.to_svg(drawing.canonicalize(design.drawing)))


class TileLibraryView(SiteAdminRequiredMixin, TemplateView):
    template_name = "rescue/tile_library.html"

    def get_context_data(self, **kwargs):
        rule_sets = {str(r.pk): r.name for r in library.library_rule_sets()}
        spec = FilterSpec(
            key=SPEC_KEY,
            fields={
                "q": clean_text,
                "kind": multi_cleaner(set(KINDS)),
                "rule_set": multi_cleaner(set(rule_sets)),
            },
            multi=frozenset({"kind", "rule_set"}),
        )
        state = resolve_filters(self.request, None, spec)
        everything = RescueTileDesign.objects.all()
        shown = everything
        if "q" in state.values:
            shown = shown.filter(name__icontains=state.values["q"])
        if "kind" in state.values:
            shown = shown.filter(kind__in=state.values["kind"])
        if "rule_set" in state.values:
            shown = shown.filter(rule_sets__pk__in=state.values["rule_set"]).distinct()
        names = {c["id"]: c["name"] for c in library.attribute_choices()}
        rows = [
            {
                "design": d,
                "svg": preview_svg(d) if d.kind == d.Kind.DRAWING else "",
                "attrs": [
                    (names.get(k) or sets.attribute_name(k), v) for k, v in sorted(d.attrs.items())
                ],
            }
            for d in shown.prefetch_related("rule_sets")
        ]
        return super().get_context_data(
            **kwargs,
            base_template="documents/_site_frame.html",
            rows=rows,
            image_url=IMAGE_URL,
            kind_choices=list(KINDS.items()),
            rule_set_choices=list(rule_sets.items()),
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=everything.count(),
                noun="tile",
                choices=(("kind", "Kind", KINDS), ("rule_set", "Rule set", rule_sets)),
            ),
        )

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") != "load":
            return HttpResponseBadRequest("Unknown action.")
        written = library.load_bundled()
        messages.success(request, f"Loaded the bundled tiles ({written} added or updated).")
        return redirect("rescue_tiles:library")


class DesignForm(forms.Form):
    """The tags and attributes of a design (and, unless it is shipped, its name)."""

    name = forms.CharField(max_length=RescueTileDesign._meta.get_field("name").max_length)
    rule_sets = forms.ModelMultipleChoiceField(
        queryset=RescueRuleSet.objects.none(),
        required=False,
        widget=PickList(rows=6, noun="rule sets selected", label="Rule sets"),
        help_text="The rule sets that can use this tile. A tile with none is usable only where "
        "no rule set is checked (the public builder).",
    )

    def __init__(self, design: RescueTileDesign, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.design = design
        self.fields["rule_sets"].queryset = library.library_rule_sets()
        self.fields["rule_sets"].initial = list(design.rule_sets.all()) if design.pk else []
        self.fields["name"].initial = design.name
        if design.kind == design.Kind.DRAWING:
            self.fields["drawing"] = forms.CharField(
                required=False, widget=forms.HiddenInput, initial=json.dumps(design.drawing)
            )
        if design.builtin:
            self.fields["name"].disabled = True
        choices = library.attribute_choices()
        for kept in design.attrs.keys() - {c["id"] for c in choices}:
            choices.append({"id": kept, "name": sets.attribute_name(kept), "flag": False})
        self.fields["name"].widget.attrs["class"] = "form-control"
        self.attr_fields = []
        for c in choices:
            field = forms.IntegerField(
                label=c["name"],
                required=False,
                min_value=0,
                max_value=1 if c["flag"] else MAX_COUNT,
                initial=design.attrs.get(c["id"], 0),
                help_text="1 if it has one, 0 if not" if c["flag"] else None,
                widget=forms.NumberInput(attrs={"class": "form-control", "style": "width:7rem"}),
            )
            self.fields[f"attr_{c['id']}"] = field
            self.attr_fields.append((c["id"], f"attr_{c['id']}"))

    @property
    def attr_bound(self):
        return [self[name] for _, name in self.attr_fields]

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        taken = RescueTileDesign.objects.filter(name__iexact=name).exclude(pk=self.design.pk)
        if taken.exists() or (
            not self.design.builtin and name.lower() in {n.lower() for n in library.bundled_names()}
        ):
            raise forms.ValidationError("A tile design already has this name.")
        return name

    def clean_drawing(self):
        try:
            return drawing.canonicalize(json.loads(self.cleaned_data["drawing"] or "null"))
        except json.JSONDecodeError:
            raise forms.ValidationError("The drawing is not readable; draw it again.") from None
        except drawing.DrawingError as error:
            raise forms.ValidationError(str(error)) from error

    def clean(self):
        data = super().clean()
        data["attrs"] = {type_id: data.get(field) or 0 for type_id, field in self.attr_fields}
        return data

    def save(self):
        """Write the design; a drawing's connections are worked out from its strokes. A
        ``ValidationError`` (the model's own checks) is left to the caller."""
        d, data = self.design, self.cleaned_data
        d.name = data["name"]
        d.attrs = sets.canonical_attrs(data["attrs"])
        if "drawing" in data:
            d.drawing = data["drawing"]
        d.full_clean(exclude=["paths"])
        if d.kind == d.Kind.DRAWING:
            d.paths = connections.design_paths(d)
        d.save()
        d.rule_sets.set(data["rule_sets"])


class DesignEditView(SiteAdminRequiredMixin, FormView):
    template_name = "rescue/tile_design_edit.html"
    form_class = DesignForm

    @cached_property
    def design(self):
        return get_object_or_404(RescueTileDesign, pk=self.kwargs["pk"])

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "design": self.design}

    def get_context_data(self, **kwargs):
        design = self.design
        is_drawing = design.kind == design.Kind.DRAWING
        return super().get_context_data(
            **kwargs,
            design=design,
            svg=preview_svg(design) if is_drawing and design.pk else "",
            image_url=IMAGE_URL,
            preview_url=reverse("rescue_tiles:library_preview") if is_drawing else "",
            base_template="documents/_site_frame.html",
        )

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "delete":
            design = self.design
            if design.builtin:
                messages.error(
                    request,
                    f"{design.name} ships with the app and cannot be deleted. "
                    "Untick its rule sets to keep it out of use.",
                )
                return redirect("rescue_tiles:library_edit", pk=design.pk)
            design.delete()
            messages.success(request, f"Deleted {design.name}.")
            return redirect("rescue_tiles:library")
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        try:
            form.save()
        except ValidationError as error:
            for message in error.messages:
                form.add_error(None, message)
            return self.form_invalid(form)
        messages.success(self.request, f"Saved {form.design.name}.")
        return redirect("rescue_tiles:library")


class DesignNewView(DesignEditView):
    """Draw a new design: the editor on a blank tile."""

    @cached_property
    def design(self):
        return RescueTileDesign(kind=RescueTileDesign.Kind.DRAWING, drawing=drawing.EMPTY)


class DesignPreviewView(SiteAdminRequiredMixin, View):
    """What the editor shows beside the tile: the drawing as the maps will draw it and the sides
    its line joins, for the strokes in the body (``{"drawing": {...}}``)."""

    def post(self, request):
        try:
            canon = drawing.canonicalize(json.loads(request.body)["drawing"])
        except (ValueError, KeyError, TypeError, drawing.DrawingError) as error:
            message = str(error) if isinstance(error, drawing.DrawingError) else "Not a drawing."
            return JsonResponse({"error": message}, status=400)
        design = {"kind": "drawing", "drawing": canon}
        return JsonResponse(
            {
                "svg": drawing.to_svg(canon),
                "joins": connections.describe(connections.design_paths(design)),
                "junctions": connections.junction_info(design),
            }
        )


class DesignCopyView(LibraryCopyView):
    edit_route = "rescue_tiles:library_edit"

    def rows(self):
        return RescueTileDesign.objects.all()

    def copy(self, row):
        return library.copy_in_library(row)
