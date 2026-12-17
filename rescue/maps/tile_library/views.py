"""The site Line tile library page (site admins): the designs, load the bundled ones, draw a new
one, edit the name, tags and links of one (and the shapes and role of a drawing), delete a drawing,
copy one, export the tiles shown as a PDF to print."""

import json
from functools import cached_property
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
from django.db import transaction
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.http import content_disposition_header
from django.utils.safestring import mark_safe
from django.views.generic import FormView, TemplateView, View
from PIL import Image

from core.shorturl import SiteAdminRequiredMixin
from core.web.library_copy import LibraryCopyView
from core.web.saved_filters import (
    ONCE_PARAM,
    FilterSpec,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from core.web.widgets import PickList
from rescue.maps.tile_library import connections, drawing, library, sets, tile_set_pdf
from rescue.models import RescueTileDesign
from rescue.rules.models import RescueRuleSet

SPEC_KEY = "rescue_tiles_site"
BULK_MODES = ("replace", "add", "remove")
KINDS = dict(RescueTileDesign.Kind.choices)
IMAGE_URL = "images/rescue/line/tiles/"


def preview_svg(design: RescueTileDesign):
    """The shapes of a drawing design as inline SVG (numbers and palette colours only, checked on the way in)."""
    return mark_safe(drawing.to_svg(drawing.canonical_shapes(design.shapes)))


def _spec(rule_sets) -> FilterSpec:
    return FilterSpec(
        key=SPEC_KEY,
        fields={"kind": multi_cleaner(set(KINDS)), "rule_set": multi_cleaner(set(rule_sets))},
        multi=frozenset({"kind", "rule_set"}),
    )


def shown_designs(values: dict):
    """The tiles a filter shows (``values``: the filter state's cleaned values, ``kind`` and ``rule_set``
    lists): the library page lists them and the PDF export prints them."""
    shown = RescueTileDesign.objects.all()
    if "kind" in values:
        shown = shown.filter(kind__in=values["kind"])
    if "rule_set" in values:
        shown = shown.filter(rule_sets__pk__in=values["rule_set"]).distinct()
    return shown


class TileLibraryView(SiteAdminRequiredMixin, TemplateView):
    template_name = "rescue/tile_library.html"

    def get_context_data(self, **kwargs):
        rule_sets = {str(r.pk): r.name for r in library.library_rule_sets()}
        spec = _spec(rule_sets)
        state = resolve_filters(self.request, None, spec)
        everything = RescueTileDesign.objects.all()
        shown = shown_designs(state.values)
        names = {c["id"]: c["name"] for c in library.link_choices()}
        rows = [
            {
                "design": d,
                "svg": preview_svg(d) if d.kind == d.Kind.DRAWING else "",
                "links": [(names.get(k["input"], k["input"]), k["count"]) for k in d.links],
            }
            for d in shown.prefetch_related("rule_sets")
        ]
        return super().get_context_data(
            **kwargs,
            base_template="documents/_site_frame.html",
            rows=rows,
            pdf_url=f"{reverse('rescue_tiles:library_pdf')}?"
            + urlencode({**state.raw, ONCE_PARAM: 1}),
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
        action = request.POST.get("action")
        if action == "bulk_rule_sets":
            return self.bulk_rule_sets(request)
        if action == "delete":
            return self.delete_tiles(request)
        if action != "load":
            return HttpResponseBadRequest("Unknown action.")
        messages.success(request, library.load_bundled().message())
        return redirect("rescue_tiles:library")

    def delete_tiles(self, request):
        """Delete the ticked tiles (the row button posts one). A tile that ships with the app is skipped
        and named; a map that used a deleted tile keeps its own copy, so use by maps never blocks."""
        ids = [v for v in request.POST.getlist("tiles") if v.isdigit()]
        designs = list(RescueTileDesign.objects.filter(pk__in=ids))
        if not designs:
            messages.error(request, "Tick the tiles to delete first.")
            return redirect("rescue_tiles:library")
        kept = [d.name for d in designs if d.builtin]
        gone = [d for d in designs if not d.builtin]
        for d in gone:
            d.delete()
        if gone:
            messages.success(
                request,
                f"Deleted {len(gone)} tile{'s' if len(gone) != 1 else ''}"
                + (f" ({gone[0].name})." if len(gone) == 1 else "."),
            )
        if kept:
            messages.error(
                request,
                f"Kept {', '.join(kept)}: shipped with the app, it cannot be deleted. "
                "Untick its rule sets to keep it out of use.",
            )
        return redirect("rescue_tiles:library")

    def bulk_rule_sets(self, request):
        """Set the rule sets of the ticked tiles: ``mode`` replace gives each exactly ``rule_sets``, add
        keeps theirs and adds those, remove takes those away."""
        mode = request.POST.get("mode")
        if mode not in BULK_MODES:
            return HttpResponseBadRequest("Unknown mode.")
        ids = [v for v in request.POST.getlist("tiles") if v.isdigit()]
        designs = list(RescueTileDesign.objects.filter(pk__in=ids).prefetch_related("rule_sets"))
        if not designs:
            messages.error(request, "Tick the tiles to change first.")
            return redirect("rescue_tiles:library")
        picked = {
            r.pk
            for r in library.library_rule_sets().filter(
                pk__in=[v for v in request.POST.getlist("rule_sets") if v.isdigit()]
            )
        }
        if mode != "replace" and not picked:
            messages.error(request, "Pick the rule sets to " + mode + ".")
            return redirect("rescue_tiles:library")
        changed = 0
        with transaction.atomic():
            for design in designs:
                have = {r.pk for r in design.rule_sets.all()}
                want = {"replace": picked, "add": have | picked, "remove": have - picked}[mode]
                if want != have:
                    design.rule_sets.set(want)
                    changed += 1
        messages.success(
            request,
            f"Changed the rule sets of {changed} of {len(designs)} "
            f"tile{'s' if len(designs) != 1 else ''}.",
        )
        return redirect("rescue_tiles:library")


class DesignForm(forms.Form):
    """The name, tags and links of a design (and, for a drawing, its role and shapes)."""

    name = forms.CharField(max_length=RescueTileDesign._meta.get_field("name").max_length)
    rule_sets = forms.ModelMultipleChoiceField(
        queryset=RescueRuleSet.objects.none(),
        required=False,
        widget=PickList(rows=6, noun="rule sets selected", label="Rule sets"),
        help_text="The rule sets that can use this tile. A tile with none is usable only where "
        "no rule set is checked (the public builder).",
    )
    link_inputs = forms.MultipleChoiceField(
        required=False,
        widget=PickList(rows=6, noun="links selected", label="Links"),
        help_text="The rule set inputs this tile counts for (a gap, an intersection, ...). A map "
        "in a tournament keeps the ones its rule set has and clears the others.",
    )

    def __init__(self, design: RescueTileDesign, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.design = design
        self.fields["rule_sets"].queryset = library.library_rule_sets()
        self.fields["rule_sets"].initial = list(design.rule_sets.all()) if design.pk else []
        self.fields["name"].initial = design.name
        self.fields["name"].widget.attrs["class"] = "form-control"
        if design.kind == design.Kind.DRAWING:
            self.fields["shapes"] = forms.CharField(
                required=False, widget=forms.HiddenInput, initial=json.dumps(design.shapes)
            )
            self.fields["role"] = forms.ChoiceField(
                choices=RescueTileDesign.Role.choices,
                widget=forms.HiddenInput,
                initial=design.role,
            )
        choices = library.link_choices()
        for kept in {k["input"] for k in design.links} - {c["id"] for c in choices}:
            choices.append({"id": kept, "name": kept})
        counts = {k["input"]: k["count"] for k in design.links}
        self.fields["link_inputs"].choices = [(c["id"], c["name"]) for c in choices]
        self.fields["link_inputs"].initial = list(counts)
        self.count_fields = []
        for c in choices:
            self.fields[f"count_{c['id']}"] = forms.IntegerField(
                label=f"{c['name']} on this tile",
                help_text="How many times it is on the tile; usually 1.",
                required=False,
                min_value=1,
                max_value=sets.MAX_COUNT,
                initial=counts.get(c["id"], 1),
                widget=forms.NumberInput(attrs={"class": "form-control", "style": "width:7rem"}),
            )
            self.count_fields.append((c["id"], self[f"count_{c['id']}"], c["id"] in counts))

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        taken = RescueTileDesign.objects.filter(name__iexact=name).exclude(pk=self.design.pk)
        if taken.exists():
            raise forms.ValidationError("A tile design already has this name.")
        return name

    def clean_shapes(self):
        try:
            return drawing.canonical_shapes(json.loads(self.cleaned_data["shapes"] or "null"))
        except json.JSONDecodeError:
            raise forms.ValidationError("The drawing is not readable; draw it again.") from None
        except drawing.DrawingError as error:
            raise forms.ValidationError(str(error)) from error

    def clean(self):
        data = super().clean()
        links = []
        for input_id in data.get("link_inputs", []):
            count = data.get(f"count_{input_id}")
            if count is None and f"count_{input_id}" in self.errors:
                continue  # that field says what is wrong
            links.append({"input": input_id, "count": count or 1})
        data["links"] = links
        return data

    def save(self):
        """Write the design; a drawing's edges are worked out from its shapes. A ``ValidationError``
        (the model's own checks, the drawing's rules) is left to the caller."""
        d, data = self.design, self.cleaned_data
        d.name = data["name"]
        d.links = data["links"]
        if "shapes" in data:
            d.shapes = data["shapes"]
            d.role = data["role"]
        d.full_clean(exclude=["paths"])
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
            colours=drawing.COLOURS,
            base_template="documents/_site_frame.html",
        )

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
        return RescueTileDesign(kind=RescueTileDesign.Kind.DRAWING, shapes=drawing.EMPTY)


class DesignPreviewView(SiteAdminRequiredMixin, View):
    """What the editor shows beside the tile: the drawing as the maps will draw it, its edge points,
    what joins and the problems, for the design in the body (``{"shapes": [...], "role": "..."}``)."""

    def post(self, request):
        try:
            body = json.loads(request.body)
            shapes = drawing.canonical_shapes(body["shapes"])
        except (ValueError, KeyError, TypeError, drawing.DrawingError) as error:
            message = str(error) if isinstance(error, drawing.DrawingError) else "Not a drawing."
            return JsonResponse({"error": message}, status=400)
        design = {"kind": "drawing", "shapes": shapes, "role": body.get("role", "normal")}
        return JsonResponse(
            {
                "svg": drawing.to_svg(shapes),
                "edges": connections.design_edges(design),
                "joins": connections.describe(design),
                "problems": connections.check_design(design),
            }
        )


class DesignCopyView(LibraryCopyView):
    edit_route = "rescue_tiles:library_edit"

    def rows(self):
        return RescueTileDesign.objects.all()

    def copy(self, row):
        return library.copy_in_library(row)


def read_picture(image: str) -> tuple[int, int, bytes] | None:
    """A shipped tile picture as ``(width, height, RGB bytes)`` on white, None when it is not there."""
    path = finders.find(library.PICTURES + image) if library.PICTURE_NAME.match(image) else None
    if not path:
        return None
    with Image.open(path) as opened:
        flat = Image.new("RGBA", opened.size, "white")
        flat.alpha_composite(opened.convert("RGBA"))
    return (*flat.size, flat.convert("RGB").tobytes())


class TileSetPdfView(SiteAdminRequiredMixin, View):
    """The tiles the library page shows (same filter) as a PDF to print, each drawn to scale."""

    def get(self, request):
        rule_sets = {str(r.pk): r.name for r in library.library_rule_sets()}
        state = resolve_filters(request, None, _spec(rule_sets))
        pdf = tile_set_pdf.render(shown_designs(state.values), read_picture)
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename="line-tiles.pdf"
        )
        return response
