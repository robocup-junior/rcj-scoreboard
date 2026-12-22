"""The site Line tile library page (site admins): the designs, load the bundled ones, draw a new
one, edit the name, labels and links of one (and the shapes and role of a drawing), delete a drawing,
copy one, label several at once, export the tiles shown as a PDF to print.

A stage's own tiles (the Tile set tab of the map builder) use the same form, preview and bulk label
change (:mod:`rescue.maps.tile_library.stage_views`)."""

import json
from functools import cached_property
from urllib.parse import urlencode

from django import forms
from django.contrib import messages
from django.contrib.staticfiles import finders
from django.core.exceptions import ValidationError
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
from rescue.maps.tile_library import (
    connections,
    drawing,
    library,
    sets,
    stage_tiles,
    tile_set_pdf,
)
from rescue.models import RescueTileDesign

SPEC_KEY = "rescue_tiles_site"
KINDS = dict(RescueTileDesign.Kind.choices)
IMAGE_URL = "images/rescue/line/tiles/"
LABEL_MAX = 120


def preview_svg(design: RescueTileDesign):
    """The shapes of a drawing design as inline SVG (numbers and palette colours only, checked on the way in)."""
    return mark_safe(drawing.to_svg(drawing.canonical_shapes(design.shapes)))


def filter_spec(key: str, labels) -> FilterSpec:
    """The filter bar of a tile list (the library's or a stage's): ``kind`` and ``label`` lists."""
    return FilterSpec(
        key=key,
        fields={"kind": multi_cleaner(set(KINDS)), "label": multi_cleaner(set(labels))},
        multi=frozenset({"kind", "label"}),
    )


def shown_designs(tiles, values: dict):
    """The ``tiles`` (a queryset) a filter shows (``values``: the filter state's cleaned values,
    ``kind`` and ``label`` lists): the library page lists them and the PDF export prints them."""
    shown = stage_tiles.with_labels(tiles, values.get("label"))
    if "kind" in values:
        shown = shown.filter(kind__in=values["kind"])
    return shown


def clean_label(raw: str) -> str:
    """A label as typed: its words, single-spaced; "" when nothing is left."""
    return " ".join((raw or "").split())[:LABEL_MAX]


def relabel_response(request, designs, *, redirect_to):
    """Add (``action`` ``label_add``) or remove (``label_remove``) the posted label on each of
    ``designs``, at once. Returns the response that shows the list again."""
    action = request.POST.get("action")
    label = clean_label(request.POST.get("existing_label") or request.POST.get("label"))
    if not designs:
        messages.error(request, "Tick the tiles to change first.")
    elif not label:
        messages.error(request, "Type the label first.")
    else:
        add = action == "label_add"
        changed = library.relabel(designs, label, add=add)
        messages.success(
            request,
            f"{'Added' if add else 'Removed'} the label {label} "
            f"{'to' if add else 'from'} {changed} tile{'s' if changed != 1 else ''}.",
        )
    return redirect(redirect_to)


class TileLibraryView(SiteAdminRequiredMixin, TemplateView):
    template_name = "rescue/tile_library.html"

    def get_context_data(self, **kwargs):
        everything = library.library_rows()
        labels = {n: n for n in stage_tiles.labels_of(everything)}
        spec = filter_spec(SPEC_KEY, labels)
        state = resolve_filters(self.request, None, spec)
        shown = shown_designs(everything, state.values)
        names = {c["id"]: c["name"] for c in library.link_choices()}
        rows = [
            {
                "design": d,
                "svg": preview_svg(d) if d.kind == d.Kind.DRAWING else "",
                "links": [(names.get(k["input"], k["input"]), k["count"]) for k in d.links],
            }
            for d in shown
        ]
        return super().get_context_data(
            **kwargs,
            base_template="documents/_site_frame.html",
            rows=rows,
            pdf_url=f"{reverse('rescue_tiles:library_pdf')}?"
            + urlencode({**state.raw, ONCE_PARAM: 1}),
            image_url=IMAGE_URL,
            kind_choices=list(KINDS.items()),
            label_choices=list(labels.items()),
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=everything.count(),
                noun="tile",
                choices=(("kind", "Kind", KINDS), ("label", "Label", labels)),
            ),
        )

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action in ("label_add", "label_remove"):
            ids = [v for v in request.POST.getlist("tiles") if v.isdigit()]
            designs = list(library.library_rows().filter(pk__in=ids))
            return relabel_response(request, designs, redirect_to="rescue_tiles:library")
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
        designs = list(library.library_rows().filter(pk__in=ids))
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
                f"Kept {', '.join(kept)}: shipped with the app, it cannot be deleted.",
            )
        return redirect("rescue_tiles:library")


class DesignForm(forms.Form):
    """The name, labels and links of a design (and, for a drawing, its role and shapes). A design of
    a stage offers that stage's labels and its current rules' inputs, a library design the library's
    labels and the library Line rule sets' inputs."""

    name = forms.CharField(max_length=RescueTileDesign._meta.get_field("name").max_length)
    labels = forms.MultipleChoiceField(
        required=False,
        widget=PickList(rows=6, noun="labels selected", label="Labels"),
        help_text="What the tile lists are filtered by. The rules never pick a tile: a stage's "
        "builder shows the tiles of the labels you filter on.",
    )
    new_labels = forms.CharField(
        required=False,
        label="New labels",
        help_text="Labels that are not in the list yet, separated by commas.",
        widget=forms.TextInput(attrs={"class": "form-control"}),
    )
    link_inputs = forms.MultipleChoiceField(
        required=False,
        widget=PickList(rows=6, noun="links selected", label="Links"),
        help_text="The rule set inputs this tile counts for (a gap, an intersection, ...).",
    )

    def __init__(self, design: RescueTileDesign, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.design = design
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
        known = stage_tiles.labels_of(self.siblings())
        self.fields["labels"].choices = [(n, n) for n in dict.fromkeys([*known, *design.labels])]
        self.fields["labels"].initial = list(design.labels)
        choices = (
            stage_tiles.link_inputs(design.stage) if design.stage_id else library.link_choices()
        )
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

    def siblings(self):
        """The tiles whose names and labels this design shares: its stage's, or the library's."""
        design = self.design
        return stage_tiles.rows(design.stage) if design.stage_id else library.library_rows()

    def clean_name(self):
        name = self.cleaned_data["name"].strip()
        taken = self.siblings().filter(name__iexact=name).exclude(pk=self.design.pk)
        if taken.exists():
            where = "This stage already has" if self.design.stage_id else "The library already has"
            raise forms.ValidationError(f"{where} a tile named {name}.")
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
        typed = [clean_label(t) for t in data.get("new_labels", "").split(",")]
        data["labels"] = list(dict.fromkeys([*data.get("labels", []), *filter(None, typed)]))
        return data

    def save(self):
        """Write the design; a drawing's edges are worked out from its shapes. A change to what a
        stage's copy holds (not its labels) marks it edited: "Update from the site library" then
        leaves it alone. A ``ValidationError`` (the model's own checks, the drawing's rules) is left
        to the caller."""
        d, data = self.design, self.cleaned_data
        before = library.content_hash(vars(d)) if d.pk and d.stage_id else None
        d.name = data["name"]
        d.links = data["links"]
        d.labels = data["labels"]
        if "shapes" in data:
            d.shapes = data["shapes"]
            d.role = data["role"]
        d.full_clean(exclude=["paths"])
        if d.stage_id:
            d.lost_links = []  # saved: whatever it links to now is what the person picked
            if before is not None and library.content_hash(vars(d)) != before:
                d.edited = True
        d.save()


class DesignFormPage:
    """The tile form page, for a new design or a stored one. A view says which design (``design``),
    where to go back to (``back_url``), the drawing preview's URL and the page frame."""

    template_name = "rescue/tile_design_edit.html"
    form_class = DesignForm

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "design": self.design}

    def preview_url(self) -> str:
        raise NotImplementedError

    def back_url(self) -> str:
        raise NotImplementedError

    def frame(self) -> dict:
        raise NotImplementedError

    def get_context_data(self, **kwargs):
        design = self.design
        is_drawing = design.kind == design.Kind.DRAWING
        return super().get_context_data(
            **kwargs,
            design=design,
            svg=preview_svg(design) if is_drawing and design.pk else "",
            image_url=IMAGE_URL,
            preview_url=self.preview_url() if is_drawing else "",
            colours=drawing.COLOURS,
            back_url=self.back_url(),
            lost=[
                f"{sets.input_name(k['input'])}"
                + (f" \u00d7 {k['count']}" if k["count"] != 1 else "")
                for k in design.lost_links
            ],
            **self.frame(),
        )

    def form_valid(self, form):
        try:
            form.save()
        except ValidationError as error:
            for message in error.messages:
                form.add_error(None, message)
            return self.form_invalid(form)
        messages.success(self.request, f"Saved {form.design.name}.")
        return redirect(self.back_url())


def preview_response(request):
    """What the editor shows beside the tile: the drawing as the maps will draw it, its edge points,
    what joins and the problems, for the design in the body (``{"shapes": [...], "role": "..."}``)."""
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


class DesignEditView(SiteAdminRequiredMixin, DesignFormPage, FormView):
    @cached_property
    def design(self):
        return get_object_or_404(library.library_rows(), pk=self.kwargs["pk"])

    def preview_url(self):
        return reverse("rescue_tiles:library_preview")

    def back_url(self):
        return reverse("rescue_tiles:library")

    def frame(self):
        return {"base_template": "documents/_site_frame.html"}


class DesignNewView(DesignEditView):
    """Draw a new design: the editor on a blank tile."""

    @cached_property
    def design(self):
        return RescueTileDesign(kind=RescueTileDesign.Kind.DRAWING, shapes=drawing.EMPTY)


class DesignPreviewView(SiteAdminRequiredMixin, View):
    """The editor's live preview of the design in the body."""

    def post(self, request):
        return preview_response(request)


class DesignCopyView(LibraryCopyView):
    edit_route = "rescue_tiles:library_edit"

    def rows(self):
        return library.library_rows()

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
        everything = library.library_rows()
        labels = {n: n for n in stage_tiles.labels_of(everything)}
        state = resolve_filters(request, None, filter_spec(SPEC_KEY, labels))
        pdf = tile_set_pdf.render(shown_designs(everything, state.values), read_picture)
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=True, filename="line-tiles.pdf"
        )
        return response
